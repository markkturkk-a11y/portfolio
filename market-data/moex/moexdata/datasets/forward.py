"""Forward-only datasets (BACKFILL_PLAN §5): ISS keeps these only for the current / previous session or only as a
snapshot of "now", so they cannot be backfilled later. Every task is queued AHEAD of the whole backfill and of the
daily job (priority P_FWD = -2e9, see _prio); the schedule is in docs/datasets/forward.md.

fwd_trades       all trades of one session of a market from the token feed (apim):
                     /iss/engines/{e}/markets/{m}/trades?limit=5000 ; next pages {cursor}=<last>&next_trade=1
                 forts, options  WITH aggressor side (BUYSELL), open interest after the trade (OPENPOSITION), RECNO,
                                 SYSTIME -- the anonymous tick history has none of them. Key = TRADE_SESSION_DATE (the
                                 clearing session: Sat+Sun weekend trades belong to Monday). Cursor RECNO. The session
                                 D-1 stays available through previous_session=1 while the next session is current.
                 shares          insurance copy of the day (D-008) with SYSTIME/PERIOD/DECIMALS. Key = TRADEDATE
                                 (calendar day; weekend days are separate files). Cursor TRADENO. previous_session=1 is
                                 ignored here: only the current feed, until the next day starts.
                 bonds           NOT a default market: the token does not cover bonds (x-micexpassport-marker 'denied'),
                                 the answer is the anonymous view -- 15 minutes late during the session and EMPTY after
                                 it (checked 2026-09-27 01:07: 0 rows on apim and on iss). Complete bond trades come
                                 from the tick history (dataset `ticks`, D+1, with YIELD/ACCINT/BUYSELL). markets=bonds
                                 still works: the session end is shifted by the delay, an empty feed is never a 0-row
                                 success.
                 -> lake/fwd_trades/market={m}/year={Y}/{D}.parquet
                 checkpoint=true plans a copy of the RUNNING session instead (weekend insurance, see below):
                 -> lake/fwd_trades_ckpt/market={m}/session={D}/{today}.parquet ; the final task of session D merges
                    rows that only a checkpoint has (dedup by TRADENO) into its file.
                 max_pages=N (tests / sampling only): key {m}/{D}/sample{N} -> lake/fwd_trades_sample/... -- a sample
                 never occupies the key or the file of the real session.
fwd_index_ticks  index values of one calendar day (IMOEX, RTSI, sector indices ~1/s; bond indices ~1/15 s), anonymous:
                     /iss/engines/stock/markets/index/securities/{SECID}/trades?start=N&limit=5000[&previous_session=1]
                 One task = (group, day). Groups: core (core-40 + money/bond core) and the other indices valued in the
                 last 10 days per board (SNDX, RTSI, MMIX, INPF, AGRO, INAV, other): ~570 indices.
                 Weekend values (IMOEX, RGBI ... are computed in the weekend session) carry TRADE_SESSION_DATE = Monday,
                 so the key is TRADEDATE. -> lake/fwd_index_ticks/group={g}/year={Y}/{D}.parquet
fwd_snapshot     /iss/engines/{e}/markets/{m}/securities (securities, marketdata, marketdata_yields) of whole markets:
                 lot, issue size, list level, coupons/offers, FORTS/options specs and margins, closing bid/offer ...
                 (anonymous: marketdata is 15 min late while a market trades; the planned slots are outside hours)
                 -> lake/fwd_snapshot/block={b}/engine={e}/market={m}/year={Y}/{D}T{HHMM}.parquet
fwd_specs        the same for FORTS + options only, planned at extra times of the day (06:30 before the morning
                 session; 00:30 is covered by fwd_snapshot); same lake folder as fwd_snapshot.
fwd_cbr          CBR rates /iss/statistics/engines/currency/markets/selt/rates (cbrf, wap_rates) and CBR operations
                 /iss/statistics/engines/state/rates (auctions, fixed): only a current snapshot exists.
                 -> lake/fwd_cbr/block={b}/year={Y}/{D}T{HHMM}.parquet
fwd_calendar     /iss/engines/{stock,currency,futures} (timetable, dailytable, session_schedule) and
                 /iss/rms/engines/stock/objects/settlementscalendar?year=Y (this and next year).
                 -> lake/fwd_calendar/block={b}/engine={e}/year={Y}/{D}.parquet

Snapshot rows get snapshot_ts (naive Moscow time of the answer), snapshot_trade_date and snapshot_session_date (the
answer's dataversion). Trade and index rows are kept exactly as served (lower-case columns, ISS types).

Session rules (checked live 2026-09-26/27, a weekend with a Saturday session):
- FORTS/options: current = the running clearing session (2026-09-28 from Saturday 10:00 on), previous_session=1 =
  the one before (2026-09-25). previous_session=1 has an empty window at night between the switch of the current
  session and the first trades of the new one -- the task then waits (RetryLater, no attempt spent).
- shares and indices: the current feed held only the running calendar day (Saturday from its first trade/value on);
  whether Sunday's feed still holds Saturday is not verified, so a feed spanning several days is accepted (the rows of
  D are kept, the scan stops at the first page that reaches a later day, the earlier days are planned too).
- A session D is complete after D 23:55 MSK (evening sessions end 23:50). A shares day that is a Saturday/Sunday is
  complete after 19:05 if its last trade reached the end of the weekend session (>= 18:59) and is >= 10 min old (a
  working Saturday trades until 23:50; anything else waits for 23:55). Index days always wait for 23:55: IMOEX stops
  at 19:00 while other indices may run to 23:50. A delayed feed (bonds) is judged at now - 15 min.
- The live trades feed of FORTS/options has NO off-market (negotiated) deals: Σ NUMTRADES of marketdata and the tick
  history count them (options 2026-09-25: 16 345 feed rows + 6 with OFFMARKETDEAL=1 = 16 351). reconcile_with_ticks()
  checks the exact identity against lake/ticks once the tick history of the day is collected.

Completeness guards (a failed guard = IncompleteData, the runner retries): every page must carry the `trades` block
(an empty 200 body is not "the end"); the cursor strictly increases across pages; a token market must answer with
marker 'granted' (the anonymous view has 0 rows); the end of a scan is proven by reversed=1&limit=1 (its cursor must
equal the last one read) unless the scan passed into a later day; a served session without any trade is not saved.
A day that is no longer served raises Gone (permanent: the task fails = a reported gap), except when a complete file
of an earlier run exists: then that file is kept and the task is done (idempotent re-runs).
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..blocks import block_table, concat, rows
from ..config import Paths
from ..http import NotFound
from ..state import Task
from ..store import lake_file, read_meta, write_parquet
from .base import Ctx, Dataset, IncompleteData, RetryLater, get_retry_empty, register, today_msk

log = logging.getLogger("moexdata.forward")

PAGE = 5000
SESSION_CLOSE = dt.time(23, 55)       # evening sessions end 23:50
WEEKEND_CLOSE = dt.time(19, 5)        # weekend sessions end 19:00 ...
WEEKEND_LAST = dt.time(18, 59)        # ... so a finished weekend day has its last trade at / after 18:59
QUIET = dt.timedelta(minutes=10)      # "no trade for 10 min" = the weekend session is over
NUMTRADES_TOL = (50, 0.01)            # feed may lack off-market deals: shortfall <= max(50, 1 %) vs Σ NUMTRADES
NO_DELAY = dt.timedelta(0)
ANON_DELAY = dt.timedelta(minutes=15)  # the anonymous view (marker 'denied') shows the market 15 minutes late
WAIT_START = 1800                     # RetryLater: not started / previous_session night window / empty feed
MAX_FEED_DAYS = 7                     # a feed "spanning" more calendar days than this is not trusted as multi-day

# Queue order: forward-only data expires within a day, so it goes before every backfill phase (0..8 * 1e9) and before
# the daily job's band (-1e9 ... -5e8). Inside: band, then sub-order, then OLDEST date first (it expires first).
P_FWD = -2e9
BAND_SNAPSHOT, BAND_CBR, BAND_CALENDAR, BAND_TRADES, BAND_INDEX_CORE, BAND_INDEX_OTHER = range(6)


def _prio(band: int, d: dt.date, sub: int = 0) -> float:
    return P_FWD + band * 1e7 + sub * 1e5 + (d.toordinal() - 739000)


class Gone(NotFound):
    """The requested session is no longer (or never was) served: permanent -> task 'failed' = a gap to report."""


def now_msk() -> dt.datetime:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).replace(tzinfo=None)


def _as_date(v) -> dt.date | None:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _as_dt(v) -> dt.datetime | None:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v
    try:
        return dt.datetime.fromisoformat(str(v)[:19])
    except ValueError:
        return None


def finished(d: dt.date, now: dt.datetime | None = None, kind: str = "clearing",
             last_ts: dt.datetime | None = None, delay: dt.timedelta = NO_DELAY) -> bool:
    """Is session/day d over -- and fully visible in a feed that lags real time by `delay`? clearing: after d 23:55.
    calendar: after d 23:55, or on Sat/Sun after 19:05 when the last trade (last_ts) reached the end of the weekend
    session (>= 18:59) and is >= 10 minutes old; a working Saturday (trades until 23:50) or a feed whose last trade is
    earlier than 18:59 (shortened session, halted or delayed feed) waits for 23:55."""
    now = (now or now_msk()) - delay
    if now >= dt.datetime.combine(d, SESSION_CLOSE):
        return True
    if kind == "calendar" and d.isoweekday() >= 6 and now >= dt.datetime.combine(d, WEEKEND_CLOSE):
        return (last_ts is not None and last_ts >= dt.datetime.combine(d, WEEKEND_LAST)
                and now - last_ts >= QUIET)
    return False


def until_finished(d: dt.date, now: dt.datetime | None = None, kind: str = "clearing",
                   last_ts: dt.datetime | None = None, delay: dt.timedelta = NO_DELAY) -> float:
    """Seconds to wait before `finished` can turn true (the RetryLater delay): 2 min .. 1 h."""
    now = now or now_msk()
    target = dt.datetime.combine(d, SESSION_CLOSE) + delay
    if kind == "calendar" and d.isoweekday() >= 6:
        wk = dt.datetime.combine(d, WEEKEND_CLOSE) + delay
        if last_ts is not None:
            wk = max(wk, last_ts + QUIET + delay)
        target = min(target, wk)
    return max(120.0, min(3600.0, (target - now).total_seconds() + 60))


def dataversion(doc: dict) -> tuple[dt.date | None, dt.date | None]:
    """(trade_date, trade_session_date) of an answer's dataversion block."""
    r = rows(doc, "dataversion")
    if not r:
        return None, None
    return _as_date(r[0].get("trade_date")), _as_date(r[0].get("trade_session_date"))


def row_date(doc: dict, col: str, last: bool = False) -> dt.date | None:
    r = rows(doc, "trades")
    return _as_date(r[-1 if last else 0].get(col)) if r else None


def row_ts(doc: dict, last: bool = True) -> dt.datetime | None:
    """Timestamp of the first/last trade of a page: SYSTIME, else TRADEDATE + TRADETIME."""
    r = rows(doc, "trades")
    if not r:
        return None
    x = r[-1 if last else 0]
    return _as_dt(x.get("SYSTIME")) or _as_dt(f"{x.get('TRADEDATE')} {str(x.get('TRADETIME'))[:8]}")


def _span(a: dt.date | None, b: dt.date | None) -> list[dt.date]:
    """Calendar days a..b (inclusive); [b] alone when a is missing, after b or implausibly far before it."""
    if b is None:
        return []
    if a is None or a > b or (b - a).days > MAX_FEED_DAYS:
        return [b]
    return [a + dt.timedelta(days=i) for i in range((b - a).days + 1)]


def _stamp(t: pa.Table, ts: dt.datetime, dv: tuple) -> pa.Table:
    n = t.num_rows
    t = t.append_column("snapshot_ts", pa.array([ts] * n, type=pa.timestamp("ms")))
    t = t.append_column("snapshot_trade_date", pa.array([dv[0]] * n, type=pa.date32()))
    return t.append_column("snapshot_session_date", pa.array([dv[1]] * n, type=pa.date32()))


def _page(doc: dict, what: str) -> pa.Table:
    """The `trades` block of an answer. A missing block / an empty 200 body is NOT the end of the data."""
    if doc.get("_empty_body") or not isinstance(doc.get("trades"), dict):
        raise IncompleteData(f"{what}: no trades block in the answer ({[k for k in doc if not k.startswith('_')]})")
    return block_table(doc, "trades")


def _check_col(t: pa.Table, col: str, d: dt.date, what: str) -> None:
    """Every row of t has col == d, else IncompleteData."""
    if not t.num_rows:
        return
    c = t.column(col)
    bad = (pc.sum(pc.not_equal(c, pa.scalar(d, pa.date32()))).as_py() or 0) + c.null_count
    if bad:
        raise IncompleteData(f"{what}: {bad} rows with {col} != {d}")


def _only(t: pa.Table, col: str, d: dt.date) -> tuple[pa.Table, int]:
    """Rows of t with col == d, and the number of other rows dropped."""
    if not t.num_rows:
        return t, 0
    keep = t.filter(pc.fill_null(pc.equal(t.column(col), pa.scalar(d, pa.date32())), False))
    return keep, t.num_rows - keep.num_rows


def _last_date(t: pa.Table, col: str) -> dt.date | None:
    return t.column(col)[t.num_rows - 1].as_py() if t.num_rows else None


def _check_increasing(values: list, last, what: str) -> None:
    prev = last
    for v in values:
        if v is None or (prev is not None and v <= prev):
            raise IncompleteData(f"{what}: cursor not strictly increasing ({prev} -> {v})")
        prev = v


def _list(v) -> list[str] | None:
    """A list option given as JSON (-o markets=["forts"]) or as plain text (-o markets=forts,options -- PowerShell
    5.1 strips the inner double quotes of native-exe arguments, so the JSON form can arrive as '[forts,options]')."""
    if v is None or isinstance(v, list):
        return v
    items = [x.strip().strip("'\"") for x in str(v).strip().strip("[]").split(",")]
    return [x for x in items if x] or None


def _requeue_failed(ctx: Ctx, dataset: str, keys: list[str]) -> None:
    """plan() only plans what is served right now; a task of such a session that failed earlier gets its attempts
    back."""
    if keys and ctx.state is not None:
        n = ctx.state.requeue(dataset, keys, statuses=("failed",))
        if n:
            ctx.extra.setdefault("plan_errors", []).append(f"{dataset}: re-queued {n} failed task(s) still served")


def _kept(path: Path, ctx: Ctx, why: str) -> int | None:
    """A re-run of a task whose data is no longer served: keep the complete file of an earlier run (idempotence)."""
    if not path.exists():
        return None
    meta = read_meta(path)
    if meta.get("partial"):
        return None
    ctx.extra["note"] = f"{why}; kept the file written {meta.get('fetched_at')}"
    return int(meta.get("rows") or pq.read_metadata(path).num_rows)


# ── fwd_trades ──────────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class TradeMarket:
    engine: str
    market: str
    cursor: str        # page cursor column: 'recno' (FORTS/options) | 'tradeno' (stock)
    kind: str          # 'clearing': key TRADE_SESSION_DATE, previous_session served | 'calendar': key TRADEDATE
    order: int
    token: bool = True                  # the answer must be the token view (marker 'granted'), not the anonymous one
    delay: dt.timedelta = NO_DELAY      # the feed lags real time by this much (anonymous view)

    @property
    def path(self) -> str:
        return f"/engines/{self.engine}/markets/{self.market}/trades"

    @property
    def keycol(self) -> str:
        return "trade_session_date" if self.kind == "clearing" else "tradedate"


TRADE_MARKETS = {
    "forts": TradeMarket("futures", "forts", "recno", "clearing", 0),
    "options": TradeMarket("futures", "options", "recno", "clearing", 1),
    "shares": TradeMarket("stock", "shares", "tradeno", "calendar", 2),
    "bonds": TradeMarket("stock", "bonds", "tradeno", "calendar", 3, token=False, delay=ANON_DELAY),
}
DEFAULT_TRADE_MARKETS = ["forts", "options", "shares"]      # bonds: see the module docstring


def _check_marker(spec: TradeMarket, doc: dict, what: str) -> str | None:
    """x-micexpassport-marker of an apim answer; 'denied' where the token is needed = the anonymous 0-row view."""
    m = doc.get("_marker")
    if spec.token and m == "denied":
        raise IncompleteData(f"{what}: apim token not honoured (marker {m}): the answer is the anonymous view")
    return m


async def trade_sessions(ctx: Ctx, spec: TradeMarket, host: str = "apim") -> dict:
    """What a market's trade feed serves now: {'current', 'closed', 'previous', 'first', 'days'} -- `days` = the
    finished sessions/days to plan (2 requests of 1 row)."""
    now = now_msk()
    if spec.kind == "clearing":
        doc = await ctx.get(host, spec.path, {"limit": 1})
        cur = row_date(doc, "TRADE_SESSION_DATE") or dataversion(doc)[1]
        pdoc = await ctx.get(host, spec.path, {"limit": 1, "previous_session": 1})
        prev = row_date(pdoc, "TRADE_SESSION_DATE")
        prev = prev if prev != cur else None
        closed = bool(cur and finished(cur, now, delay=spec.delay))
        days = {x for x in (prev, cur if closed else None) if x}
        return {"current": cur, "closed": closed, "previous": prev, "days": sorted(days), "marker": doc.get("_marker")}
    ldoc = await ctx.get(host, spec.path, {"limit": 1, "reversed": 1})           # the LAST trade = the current day
    cur, last = row_date(ldoc, "TRADEDATE"), row_ts(ldoc)
    fdoc = await ctx.get(host, spec.path, {"limit": 1})                          # the FIRST trade of the feed
    first = row_date(fdoc, "TRADEDATE")
    closed = bool(cur and finished(cur, now, "calendar", last, spec.delay))
    days = set(_span(first, cur)[:-1]) if cur else set()       # days before the current one are complete in the feed
    if closed:
        days.add(cur)
    return {"current": cur, "closed": closed, "previous": None, "first": first, "days": sorted(days),
            "last_trade": str(last) if last else None, "marker": ldoc.get("_marker")}


def ckpt_dir(p: Paths, market: str, session: dt.date) -> Path:
    return p.lake / "fwd_trades_ckpt" / f"market={market}" / f"session={session.isoformat()}"


def merge_checkpoints(table: pa.Table, p: Paths, market: str, session: dt.date, cursor: str) -> tuple[pa.Table, int]:
    """Add the rows that only checkpoint files of the session have (by TRADENO); returns (table, rows added)."""
    files = sorted(ckpt_dir(p, market, session).glob("*.parquet"))
    if not files:
        return table, 0
    ck = concat([pq.read_table(f) for f in files])
    if not ck.num_rows:
        return table, 0
    have = table.column("tradeno") if table.num_rows else pa.array([], pa.int64())
    extra = ck.filter(pc.invert(pc.is_in(ck.column("tradeno"), value_set=have)))
    if not extra.num_rows:
        return table, 0
    seen, first = set(), []                                    # a trade in two checkpoints: keep it once
    for i, x in enumerate(extra.column("tradeno").to_pylist()):
        if x not in seen:
            seen.add(x)
            first.append(i)
    extra = extra.take(pa.array(first, pa.int64()))
    out = concat([table, extra])
    return out.take(pc.sort_indices(out, sort_keys=[(cursor, "ascending")])), extra.num_rows


def reconcile_with_ticks(p: Paths, market: str, d: str | dt.date) -> dict:
    """Exact QA of fwd_trades against the anonymous tick history of the same day (lake/ticks, dataset `ticks`):
    every on-book trade of the tick history must be in the feed and vice versa. For FORTS/options the feed has no
    off-market deals (OFFMARKETDEAL=1), which are therefore expected to be missing. No requests."""
    d = dt.date.fromisoformat(str(d))
    fwd_f = lake_file(p, "fwd_trades", f"market={market}", f"year={d.year}", name=d.isoformat())
    tick_f = lake_file(p, "ticks", f"market={market}", f"year={d.year}", name=d.isoformat())
    out = {"market": market, "date": d.isoformat(), "fwd_file": fwd_f.exists(), "ticks_file": tick_f.exists()}
    if not (fwd_f.exists() and tick_f.exists()):
        out["ok"] = None
        return out
    fwd = set(pq.read_table(fwd_f, columns=["tradeno"]).column("tradeno").to_pylist())
    tk = pq.read_table(tick_f)
    offm = set()
    if "offmarketdeal" in tk.column_names:
        m = pc.fill_null(pc.equal(tk.column("offmarketdeal"), 1), False)
        offm = set(tk.filter(m).column("tradeno").to_pylist())
    ticks = set(tk.column("tradeno").to_pylist())
    missing, extra = ticks - offm - fwd, fwd - ticks
    out.update(fwd=len(fwd), ticks=len(ticks), offmarket=len(offm), missing=len(missing), extra=len(extra),
               offmarket_in_fwd=len(offm & fwd), ok=not missing and not extra)
    return out


@register
class FwdTrades(Dataset):
    name = "fwd_trades"
    lane = "apim"
    host = "apim"
    description = "session trades of FORTS/options (BUYSELL, OPENPOSITION, RECNO) and shares (apim, forward-only)"

    async def plan(self, ctx: Ctx, markets: list[str] | None = None, dates: list[str] | None = None,
                   max_pages: int | None = None, checkpoint: bool = False, **_) -> list[Task]:
        """Default: every finished session/day the feeds serve now (+ failed tasks of those are re-queued).
        dates=...: those sessions/days. checkpoint=true: a copy of the running session (or of `dates`).
        max_pages=N: a sample of N pages under its own key and folder (tests)."""
        markets, dates = _list(markets), _list(dates)
        checkpoint = checkpoint in (True, 1, "1", "true", "True", "yes")
        max_pages = int(max_pages) if max_pages else None
        today = today_msk().isoformat()
        out = []
        for m in markets or DEFAULT_TRADE_MARKETS:
            if m not in TRADE_MARKETS:
                raise ValueError(f"unknown market {m!r}; known: {sorted(TRADE_MARKETS)}")
            spec = TRADE_MARKETS[m]
            extra = {"max_pages": max_pages} if max_pages else {}
            if dates:
                ds = [dt.date.fromisoformat(x) for x in dates]
            else:
                s = await trade_sessions(ctx, spec)
                ctx.extra.setdefault("sessions", {})[m] = {k: str(v) for k, v in s.items()}
                if spec.token and s.get("marker") == "denied":
                    ctx.extra.setdefault("plan_errors", []).append(f"{m}: apim token not honoured (marker denied)")
                ds = ([s["current"]] if s["current"] else []) if checkpoint else s["days"]
            for d in ds:
                if checkpoint:
                    out.append(self.task(f"{m}/{d.isoformat()}/ckpt-{today}", _prio(BAND_TRADES, d, spec.order),
                                         market=m, date=d.isoformat(), checkpoint=today, **extra))
                else:
                    sfx = f"/sample{max_pages}" if max_pages else ""
                    out.append(self.task(f"{m}/{d.isoformat()}{sfx}", _prio(BAND_TRADES, d, spec.order), market=m,
                                         date=d.isoformat(), **extra))
        _requeue_failed(ctx, self.name, [t.key for t in out])
        return out

    @staticmethod
    def file(p: Paths, market: str, d: dt.date, sample: int | None = None) -> Path:
        if sample:
            return lake_file(p, "fwd_trades_sample", f"market={market}", f"year={d.year}",
                             name=f"{d.isoformat()}_p{sample}")
        return lake_file(p, "fwd_trades", f"market={market}", f"year={d.year}", name=d.isoformat())

    async def _locate(self, ctx: Ctx, spec: TradeMarket, d: dt.date, ckpt: bool) -> tuple[str, dict | None]:
        """Where session/day d is served now: ('current'|'previous', first page or None). Raises Gone (no longer
        served), RetryLater (not started / still running / night window / empty feed) or IncompleteData."""
        now = now_msk()
        if spec.kind == "calendar":
            last = await ctx.get("apim", spec.path, {"limit": 1, "reversed": 1})
            _page(last, f"{spec.path} last trade")
            _check_marker(spec, last, spec.path)
            cur, lts = row_date(last, "TRADEDATE"), row_ts(last)
            if cur is None:
                raise RetryLater(f"{spec.path}: empty feed (no trade of the current day yet; marker "
                                 f"{last.get('_marker')})", WAIT_START)
            if cur < d:
                raise RetryLater(f"{spec.path}: day {d} has not started (current {cur})", WAIT_START)
            if cur == d:
                if not ckpt and not finished(d, now, "calendar", lts, spec.delay):
                    raise RetryLater(f"{spec.path}: day {d} is still trading (last {lts}, delay {spec.delay})",
                                     until_finished(d, now, "calendar", lts, spec.delay))
                return "current", None
            first = await ctx.get("apim", spec.path, {"limit": 1})         # does the feed still hold day d?
            f = row_date(first, "TRADEDATE")
            if f is not None and f <= d:
                return "current", None                                      # yes, and a later day proves d complete
            raise Gone(f"{spec.path}: day {d} not served any more (feed {f}..{cur}); no previous_session here")
        doc = await get_retry_empty(ctx, "apim", spec.path, {"limit": PAGE}, "trades")
        _page(doc, spec.path)
        _check_marker(spec, doc, spec.path)
        cur = row_date(doc, "TRADE_SESSION_DATE") or dataversion(doc)[1]
        if cur == d:
            if not ckpt and not finished(d, now, delay=spec.delay):
                raise RetryLater(f"{spec.path}: session {d} is still running", until_finished(d, now, delay=spec.delay))
            return "current", doc
        if cur is None or cur < d:
            raise RetryLater(f"{spec.path}: session {d} has not started (current {cur})", WAIT_START)
        pdoc = await get_retry_empty(ctx, "apim", spec.path, {"limit": PAGE, "previous_session": 1}, "trades")
        _page(pdoc, f"{spec.path} previous_session")
        _check_marker(spec, pdoc, spec.path)
        prev = row_date(pdoc, "TRADE_SESSION_DATE")
        if prev == d:
            return "previous", pdoc
        if prev is None:     # the night window: the new session is current, previous_session not served yet
            raise RetryLater(f"{spec.path}: session {d}: previous_session empty now (current {cur})", WAIT_START)
        raise Gone(f"{spec.path}: session {d} not served any more (current {cur}, previous {prev})")

    async def _feed_end(self, ctx: Ctx, spec: TradeMarket, src: str):
        """Cursor value of the last trade of the feed (reversed=1&limit=1): proves that a scan reached the end."""
        q = {"limit": 1, "reversed": 1, **({"previous_session": 1} if src == "previous" else {})}
        doc = await ctx.get("apim", spec.path, q)
        _page(doc, f"{spec.path} end check")
        _check_marker(spec, doc, f"{spec.path} end check")
        r = rows(doc, "trades")
        return r[0].get(spec.cursor.upper()) if r else None

    async def run(self, ctx: Ctx, task: Task) -> int:
        m, d = task.p["market"], dt.date.fromisoformat(task.p["date"])
        spec = TRADE_MARKETS[m]
        max_pages, ckpt = task.p.get("max_pages"), task.p.get("checkpoint")
        sample = int(max_pages) if max_pages and not ckpt else None
        out_f = self.file(ctx.paths, m, d, sample)
        try:
            src, doc = await self._locate(ctx, spec, d, bool(ckpt))
        except Gone as e:
            kept = None if (ckpt or sample) else _kept(out_f, ctx, "session no longer served")
            if kept is None:
                raise
            log.info("%s: %s", task.key, e)
            return kept
        extra = {"previous_session": 1} if src == "previous" else {}
        if doc is None:
            doc = await get_retry_empty(ctx, "apim", spec.path, {"limit": PAGE}, "trades")
        marker = doc.get("_marker")
        tables: list[pa.Table] = []
        last, pages, partial, dropped, beyond = None, 0, False, 0, False
        while True:
            pages += 1
            what = f"{spec.path} {d} page {pages}"
            t = _page(doc, what)
            _check_marker(spec, doc, what)
            n_page = t.num_rows
            if n_page:
                vals = t.column(spec.cursor).to_pylist()
                _check_increasing(vals, last, f"{what} {spec.cursor}")
                last = vals[-1]
                if spec.kind == "clearing":
                    _check_col(t, spec.keycol, d, what)
                else:                                  # a calendar feed may hold several days: keep d only
                    beyond = (_last_date(t, spec.keycol) or d) > d
                    t, n = _only(t, spec.keycol, d)
                    dropped += n
                if t.num_rows:
                    tables.append(t)
            if n_page < PAGE or beyond:
                break
            if max_pages and pages >= int(max_pages):
                partial = True                         # sampling / tests only
                break
            doc = await get_retry_empty(ctx, "apim", spec.path, {"limit": PAGE, spec.cursor: last, "next_trade": 1,
                                                                 **extra}, "trades")
        table = concat(tables)
        if table.num_rows:
            n_unique = pc.count_distinct(table.column("tradeno")).as_py()
            if n_unique != table.num_rows:
                raise IncompleteData(f"{spec.path} {d}: {table.num_rows - n_unique} duplicate TRADENO")
        # the scan reached the end of the feed -- or passed into a later day, which proves day d complete
        end_verified = "later_day" if beyond else None
        if not beyond and not partial and not ckpt and last is not None:
            end = await self._feed_end(ctx, spec, src)
            if end != last:
                raise IncompleteData(f"{spec.path} {d}: scan stopped at {spec.cursor} {last}, the feed ends at {end}")
            end_verified = "reversed"
        meta = {"dataset": self.name, "key": task.key, "src": spec.path, "session_src": src, "pages": pages,
                "partial": partial or bool(ckpt), "other_day_rows": dropped, "marker": marker,
                "delay_min": spec.delay.total_seconds() / 60, "end_verified": end_verified}
        if ckpt:
            if not table.num_rows:
                ctx.extra["note"] = f"checkpoint {d}: no trades yet"
                return 0
            write_parquet(ckpt_dir(ctx.paths, m, d) / f"{ckpt}.parquet", table, meta)
            ctx.extra["note"] = f"checkpoint {src} {pages}p"
            return table.num_rows
        from_ckpt = 0
        if not sample:
            table, from_ckpt = merge_checkpoints(table, ctx.paths, m, d, spec.cursor)
        if table.num_rows == 0:
            if dropped:                                # the feed spans d but holds only other days' trades
                ctx.extra["note"] = f"no trades on {d} ({dropped} rows of other days in the feed)"
                return 0
            raise IncompleteData(f"{spec.path} {d}: the served session returned no trade at all ({src}, marker "
                                 f"{marker})")
        # completeness vs Σ NUMTRADES of the market's marketdata -- FORTS/options, only while d is the current session
        numtrades = None
        if spec.kind == "clearing" and src == "current" and not partial:
            md = await ctx.get("apim", f"/engines/{spec.engine}/markets/{spec.market}/securities",
                               {"iss.only": "marketdata",
                                "marketdata.columns": "SECID,NUMTRADES,TRADE_SESSION_DATE"})
            mrows = [r for r in rows(md, "marketdata") if _as_date(r.get("TRADE_SESSION_DATE")) == d]
            if mrows:                          # rows of other sessions (untraded contracts) carry old counters
                numtrades = sum(int(r.get("NUMTRADES") or 0) for r in mrows)
        meta.update(numtrades_marketdata=numtrades, from_checkpoints=from_ckpt)
        write_parquet(out_f, table, meta)
        ctx.extra["note"] = f"{src} {pages}p end={end_verified} numtrades={numtrades} ckpt+{from_ckpt}"
        if numtrades is not None:
            short = numtrades - table.num_rows
            if short < 0 or short > max(NUMTRADES_TOL[0], NUMTRADES_TOL[1] * numtrades):
                # the file is kept (best attempt); the retry re-reads the session while it is still served
                raise IncompleteData(f"{spec.path} {d}: {table.num_rows} trades vs Σ NUMTRADES {numtrades}")
        return table.num_rows


# ── fwd_index_ticks ─────────────────────────────────────────────────────────────────────────────────────────────────
# ASSET_UNIVERSE §9.2 index T1 (core-40, stock/index part) + money-market / bond / TR core of the candles module.
INDEX_CORE = [
    "IMOEX", "IMOEX2", "MOEX10", "MOEXBC", "MOEXBMI", "MRBC", "IMOEXCNY", "RTSI",
    "MOEXOG", "MOEXEU", "MOEXTL", "MOEXMM", "MOEXFN", "MOEXCN", "MOEXCH", "MOEXTN", "MOEXINN", "MOEXIT", "MOEXRE",
    "RTSOG", "RTSEU", "RTSTL", "RTSMM", "RTSFN", "RTSCR", "RTSCH", "RTSTN", "RTSIT", "RTSRE",
    "RGBI", "RGBITR", "RUCBITR", "RUCBTRNS", "RVI", "RTSVX", "RUSFARRT", "RTSUSDCUR", "RGBILP", "RUGBITR1Y",
    "MCXSM", "RUCBICP", "RUGBICP", "MOEXREPO", "MOEXREPO1W", "RUSFAR", "RUSFAR1W", "RUSFARCNY", "MCFTR", "MCFTRR",
    "MESMTR", "MREDC", "RUGBITR10Y", "RUABITR", "CREI",
]
INDEX_BOARDS = ["SNDX", "RTSI", "MMIX", "INPF", "AGRO", "INAV"]     # order = queue order of the non-core groups
INDEX_REFS = ["IMOEX", "IMOEX2"]                                    # whose sessions define the days to plan
ACTIVE_DAYS = 10                                                    # an index is "active" if valued in the last N days
IDX_PATH = "/engines/stock/markets/index/securities/{}/trades"


async def _edge(ctx: Ctx, secid: str, src: str, last: bool) -> tuple[dt.date | None, dt.datetime | None]:
    """(day, time) of the first / last value of an index in the current / previous session (1 request of 1 row)."""
    q = {"limit": 1, **({"reversed": 1} if last else {}), **({"previous_session": 1} if src == "previous" else {})}
    doc = await ctx.get("iss", IDX_PATH.format(secid), q)
    return row_date(doc, "TRADEDATE"), row_ts(doc)


async def index_sessions(ctx: Ctx, secid: str) -> dict:
    """First/last day of the current and previous session of an index (4 requests of 1 row). Every day of the
    previous session is finished, so is every day of the current one before its last; the last day of the current
    session only after 23:55 (index days always wait for the end of the evening: other indices run to 23:50)."""
    cur, last = await _edge(ctx, secid, "current", True)
    cur_first, _ = await _edge(ctx, secid, "current", False)
    prev, _ = await _edge(ctx, secid, "previous", True)
    prev_first, _ = await _edge(ctx, secid, "previous", False)
    closed = bool(cur and finished(cur))
    days = {x for x in _span(prev_first, prev) if cur is None or x < cur}      # never the running current day
    days |= set(_span(cur_first, cur)[:-1]) if cur else set()
    if closed:
        days.add(cur)
    return {"current": cur, "closed": closed, "current_first": cur_first, "previous": prev if prev != cur else None,
            "previous_first": prev_first, "last_value": str(last) if last else None, "days": sorted(days)}


@register
class FwdIndexTicks(Dataset):
    name = "fwd_index_ticks"
    lane = "iss"
    description = "index values of a day (~1/s), current/previous session only (anonymous, forward-only)"

    async def plan(self, ctx: Ctx, groups: list[str] | None = None, dates: list[str] | None = None,
                   secids: list[str] | None = None, **_) -> list[Task]:
        groups, dates, secids = _list(groups), _list(dates), _list(secids)
        if dates:
            ds = [dt.date.fromisoformat(x) for x in dates]
        else:
            found = set()
            for ref in INDEX_REFS:
                s = await index_sessions(ctx, ref)
                ctx.extra.setdefault("sessions", {})[ref] = {k: str(v) for k, v in s.items()}
                found |= set(s["days"])
            ds = sorted(found)
        if not ds:
            return []
        members = {"manual": list(secids)} if secids else await self._members(ctx, min(ds))
        out = []
        for d in ds:
            for i, g in enumerate(groups or list(members)):
                if not members.get(g):
                    continue
                band = BAND_INDEX_CORE if g in ("core", "manual") else BAND_INDEX_OTHER
                out.append(self.task(f"{g}/{d.isoformat()}", _prio(band, d, i), group=g, date=d.isoformat(),
                                     secids=members[g]))
        _requeue_failed(ctx, self.name, [t.key for t in out])
        return out

    async def _members(self, ctx: Ctx, since: dt.date) -> dict[str, list[str]]:
        doc = await ctx.get("iss", "/engines/stock/markets/index/securities",
                            {"iss.only": "marketdata", "marketdata.columns": "SECID,BOARDID,TRADEDATE"})
        lo = since - dt.timedelta(days=ACTIVE_DAYS)
        active: dict[str, str] = {}
        for r in rows(doc, "marketdata"):
            td = _as_date(r.get("TRADEDATE"))
            if r.get("SECID") and td and td >= lo:
                active.setdefault(r["SECID"], r.get("BOARDID") or "")
        out: dict[str, list[str]] = {"core": [s for s in INDEX_CORE if s in active]}
        core = set(INDEX_CORE)
        for b in INDEX_BOARDS:
            out[b] = sorted(s for s, bb in active.items() if bb == b and s not in core)
        other = sorted(s for s, bb in active.items() if bb not in INDEX_BOARDS and s not in core)
        if other:
            out["other"] = other
        return out

    async def _series(self, ctx: Ctx, secid: str, d: dt.date,
                      order: tuple[str, ...]) -> tuple[pa.Table | None, str, bool]:
        """Values of index `secid` on day d from the first source (current / previous session) that holds d. A source
        may span several days: its rows of d are kept and the scan stops at the first page that reaches a later day;
        otherwise the scan's last TRADENO must be the source's last one (reversed=1). Returns (table | None, source or
        reason, d_inside_a_source)."""
        path = IDX_PATH.format(secid)
        seen = {}
        for src in order:
            extra = {"previous_session": 1} if src == "previous" else {}
            doc = await get_retry_empty(ctx, "iss", path, {"start": 0, "limit": PAGE, **extra}, "trades")
            _page(doc, f"{path} {src}")                # an empty 200 body is a failed answer, not "no values"
            first = row_date(doc, "TRADEDATE")
            seen[src] = str(first)
            if first is None or first > d:
                continue                               # empty, or this source starts after d
            pages, start, last, dropped, beyond = [], 0, None, 0, False
            while True:
                t = _page(doc, f"{path} {src} start={start}")
                n_page = t.num_rows
                if n_page:
                    tn = t.column("tradeno").to_pylist()
                    _check_increasing(tn, last, f"{path} {src} TRADENO start={start}")
                    last = tn[-1]
                    beyond = (_last_date(t, "tradedate") or d) > d
                    t, n = _only(t, "tradedate", d)
                    dropped += n
                    if t.num_rows:
                        pages.append(t)
                start += n_page
                if n_page < PAGE or beyond:
                    break
                doc = await get_retry_empty(ctx, "iss", path, {"start": start, "limit": PAGE, **extra}, "trades")
            if pages:
                if not beyond:                         # d is the source's last day: prove the scan reached its end
                    end = await ctx.get("iss", path, {"limit": 1, "reversed": 1, **extra})
                    er = rows(end, "trades")
                    end_no = er[0].get("TRADENO") if er else None
                    if end_no != last:
                        raise IncompleteData(f"{path} {src} {d}: scan ended at TRADENO {last}, source ends at {end_no}")
                if dropped:
                    ctx.extra.setdefault("notes", []).append(f"{secid} {src}: {dropped} rows of other days skipped")
                return concat(pages), src, True
            seen[src] += " (no value of the day)"
            if beyond:
                return None, f"no values on {d} inside the {src} session ({seen})", True
            if src == "current":
                break           # the current source ends before d: no value yet / not computed on d
        return None, f"no values on {d} ({seen})", False

    async def run(self, ctx: Ctx, task: Task) -> int:
        g, d = task.p["group"], dt.date.fromisoformat(task.p["date"])
        out_f = lake_file(ctx.paths, self.name, f"group={g}", f"year={d.year}", name=d.isoformat())
        ref = INDEX_REFS[0]
        cur, last = await _edge(ctx, ref, "current", True)
        if cur == d:
            if not finished(d):
                raise RetryLater(f"index day {d} still running ({ref} last value {last})", until_finished(d))
            order = ("current", "previous")
        elif cur is None or cur < d:
            raise RetryLater(f"index day {d} has not started ({ref} current {cur})", WAIT_START)
        else:
            cur_first, _ = await _edge(ctx, ref, "current", False)
            if cur_first is not None and cur_first <= d:
                order = ("current", "previous")        # a current session spanning several days holds d
            else:
                pf, _ = await _edge(ctx, ref, "previous", False)
                if pf is not None and pf > d:          # older than the previous session: not served any more
                    kept = _kept(out_f, ctx, f"day {d} no longer served")
                    if kept is not None:
                        return kept
                    raise Gone(f"index day {d} not served any more ({ref}: previous session from {pf}, current {cur})")
                order = ("previous", "current")
        tables, counts, skipped, srcs, inside = [], {}, {}, set(), False
        for secid in task.p["secids"]:
            t, why, ins = await self._series(ctx, secid, d, order)
            inside |= ins
            if t is None or t.num_rows == 0:
                skipped[secid] = why if t is None else "empty"
                continue
            tables.append(t)
            counts[secid] = t.num_rows
            srcs.add(why)
        table = concat(tables)
        if table.num_rows == 0:
            if g in ("core", "manual") and not inside:
                raise IncompleteData(f"index day {d}: no core index served it ({list(skipped.items())[:3]})")
            kept = _kept(out_f, ctx, f"no index values for {d} now")
            if kept is not None:
                return kept
            ctx.extra["note"] = f"no index values for {d}" + (" (inside a session: no calculation that day)"
                                                               if inside else "")
            return 0
        write_parquet(out_f, table, {"dataset": self.name, "key": task.key, "src": IDX_PATH,
                                     "session_src": sorted(srcs), "counts": counts, "skipped": skipped})
        ctx.extra["note"] = f"{len(counts)} indices, {len(skipped)} skipped"
        return table.num_rows


# ── fwd_snapshot / fwd_specs ────────────────────────────────────────────────────────────────────────────────────────
SNAPSHOT_MARKETS = ["stock/shares", "stock/bonds", "currency/selt", "futures/forts", "futures/options",
                    "stock/index", "currency/index", "stock/gcc", "stock/deposit", "stock/ndm", "otc/shares",
                    "futures/swaprates", "stock/repo", "stock/ccp"]
SNAPSHOT_BLOCKS = ["securities", "marketdata", "marketdata_yields"]


def _slot(at: str | None, now: dt.datetime) -> tuple[dt.date, str]:
    """(date, 'HHMM') of a snapshot: the given slot on today's date, else now rounded to the nearest half hour -- with
    the date of the rounded time (23:50 -> the next day's 0000; it must not collide with today's 00:00 slot)."""
    if at:
        s = str(at).replace(":", "").zfill(4)
        if len(s) != 4 or not s.isdigit() or int(s[:2]) > 23 or int(s[2:]) > 59:
            raise ValueError(f"at={at!r}: expected HHMM")
        return now.date(), s
    r = now + dt.timedelta(minutes=15)
    m = (r.hour * 60 + r.minute) // 30 * 30
    return r.date(), f"{m // 60:02d}{m % 60:02d}"


@register
class FwdSnapshot(Dataset):
    name = "fwd_snapshot"
    lane = "iss"
    description = "securities + marketdata snapshot of whole markets (forward-only: lot, specs, margins, closes)"
    folder = "fwd_snapshot"
    default_markets = SNAPSHOT_MARKETS

    async def plan(self, ctx: Ctx, markets: list[str] | None = None, at: str | None = None, **_) -> list[Task]:
        markets = _list(markets)
        d, slot = _slot(at, now_msk())
        out = []
        for i, key in enumerate(markets or self.default_markets):
            e, m = key.split("/")
            out.append(self.task(f"{e}/{m}/{d.isoformat()}T{slot}", _prio(BAND_SNAPSHOT, d, i), engine=e, market=m,
                                 date=d.isoformat(), slot=slot))
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        path = f"/engines/{p['engine']}/markets/{p['market']}/securities"
        doc = await ctx.get(self.host, path)
        ts = now_msk().replace(microsecond=0)
        if "securities" not in doc:
            raise IncompleteData(f"{path}: no securities block ({[k for k in doc if not k.startswith('_')]})")
        dv = dataversion(doc)
        d = dt.date.fromisoformat(p["date"])
        n_sec = len(rows(doc, "securities"))
        if not n_sec:                      # every default market lists instruments; empty = a bad answer / bad name
            raise IncompleteData(f"{path}: empty securities list")
        n_md = len(rows(doc, "marketdata"))
        if "marketdata" in doc and n_md != n_sec:
            ctx.extra.setdefault("notes", []).append(f"{path}: securities {n_sec} != marketdata {n_md}")
        total = 0
        for b in SNAPSHOT_BLOCKS:
            t = block_table(doc, b)
            if not t.num_rows:
                continue
            total += write_parquet(
                lake_file(ctx.paths, self.folder, f"block={b}", f"engine={p['engine']}", f"market={p['market']}",
                          f"year={d.year}", name=f"{d.isoformat()}T{p['slot']}"),
                _stamp(t, ts, dv),
                {"dataset": self.name, "key": task.key, "src": path, "snapshot_ts": ts.isoformat(),
                 "trade_date": str(dv[0]), "session_date": str(dv[1])})
        ctx.extra["note"] = f"session {dv[1]}"
        return total


@register
class FwdSpecs(FwdSnapshot):
    name = "fwd_specs"
    description = "FORTS + options securities/marketdata snapshot at extra times of day (margins, limits, fees)"
    default_markets = ["futures/forts", "futures/options"]


# ── fwd_cbr ─────────────────────────────────────────────────────────────────────────────────────────────────────────
CBR_SOURCES = [("/statistics/engines/currency/markets/selt/rates", ["cbrf", "wap_rates"]),
               ("/statistics/engines/state/rates", ["auctions", "fixed"])]


@register
class FwdCbr(Dataset):
    name = "fwd_cbr"
    lane = "iss"
    description = "CBR FX rates and CBR operation rates (snapshot only; forward-only)"

    async def plan(self, ctx: Ctx, at: str | None = None, **_) -> list[Task]:
        d, slot = _slot(at, now_msk())
        return [self.task(f"{d.isoformat()}T{slot}", _prio(BAND_CBR, d), date=d.isoformat(), slot=slot)]

    async def run(self, ctx: Ctx, task: Task) -> int:
        d = dt.date.fromisoformat(task.p["date"])
        slot = task.p.get("slot") or "0000"
        total = 0
        for path, blocks in CBR_SOURCES:
            doc = await ctx.get("iss", path)
            ts = now_msk().replace(microsecond=0)
            missing = [b for b in blocks if b not in doc]
            if missing:
                raise IncompleteData(f"{path}: blocks {missing} missing")
            for b in blocks:
                t = block_table(doc, b)
                if not t.num_rows:
                    continue
                total += write_parquet(lake_file(ctx.paths, self.name, f"block={b}", f"year={d.year}",
                                                 name=f"{d.isoformat()}T{slot}"), _stamp(t, ts, dataversion(doc)),
                                       {"dataset": self.name, "key": task.key, "src": path,
                                        "snapshot_ts": ts.isoformat()})
        return total


# ── fwd_calendar ────────────────────────────────────────────────────────────────────────────────────────────────────
CAL_ENGINES = ["stock", "currency", "futures"]
CAL_BLOCKS = ["timetable", "dailytable", "session_schedule", "session_schedule.types"]


@register
class FwdCalendar(Dataset):
    name = "fwd_calendar"
    lane = "iss"
    description = "trading calendar snapshot: engine timetable/dailytable/session_schedule + settlement calendar"

    async def plan(self, ctx: Ctx, **_) -> list[Task]:
        d = today_msk()
        return [self.task(d.isoformat(), _prio(BAND_CALENDAR, d), date=d.isoformat())]

    def _write(self, ctx: Ctx, task: Task, d: dt.date, block: str, engine: str, t: pa.Table, ts, src) -> int:
        return write_parquet(lake_file(ctx.paths, self.name, f"block={block.replace('.', '_')}", f"engine={engine}",
                                       f"year={d.year}", name=d.isoformat()), _stamp(t, ts, (None, None)),
                             {"dataset": self.name, "key": task.key, "src": src, "snapshot_ts": ts.isoformat()})

    async def run(self, ctx: Ctx, task: Task) -> int:
        d = dt.date.fromisoformat(task.p["date"])
        total = 0
        for e in CAL_ENGINES:
            path = f"/engines/{e}"
            doc = await ctx.get("iss", path)
            ts = now_msk().replace(microsecond=0)
            if "timetable" not in doc or "dailytable" not in doc:
                raise IncompleteData(f"{path}: timetable/dailytable missing")
            for b in CAL_BLOCKS:
                t = block_table(doc, b)
                if t.num_rows:
                    total += self._write(ctx, task, d, b, e, t, ts, path)
        # settlement (non-settlement days per currency) calendar: this year and the next one
        path = "/rms/engines/stock/objects/settlementscalendar"
        parts: dict[str, list[pa.Table]] = {}
        ts = now_msk().replace(microsecond=0)
        for y in (d.year, d.year + 1):
            doc = await ctx.get("iss", path, {"year": y})
            for b, v in doc.items():
                if b.startswith("_") or not isinstance(v, dict) or b.endswith((".cursor", "dataversion")):
                    continue
                t = block_table(doc, b)
                if t.num_rows:
                    parts.setdefault(b, []).append(t)
        for b, ts_list in parts.items():
            total += self._write(ctx, task, d, f"settlements_{b}", "stock", concat(ts_list), ts, path)
        return total
