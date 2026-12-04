"""Money-market and FX special sets (BACKFILL_PLAN M1-M4; ISS_API §8.7 #75, §8.8 #81-83, #86, #88-89). Lane iss,
anonymous. Dataset names are the ones daily.py (item 'money', weekly 'sdfi_list') looks for.

    rusfar_attributes  /statistics/engines/stock/markets/index/rusfar/attributes       dated snapshot (phase 0)
    sdfi_curves_list   /sdfi/curves                        the 72 SPFI swap curves, dated snapshot (phase 0)
    rusfar_stats       /statistics/engines/stock/markets/index/rusfar?date=D  since 2021-01-25; one file per month
    sdfi_curves        /sdfi/curves/{curveid}?date=D       only curves that answer JSON (probed; 3 free of 72),
                       since 2022-05-12; one file per curve x month. Method break 2025-09-22 kept raw (see doc)
    fixing_stats       /statistics/engines/currency/markets/fixing/{SECID}?from&till   series x year
                       (series discovered by sampling /fixing?date=D once a month; SRATE_* phase 1, *FIXME phase 4)
    indicative_rates   /statistics/engines/futures/markets/indicativerates/securities/{A}/{B}?from&till  pair x year
    otcindices         /history/engines/currency/markets/otcindices/boards/{b}/securities/{s}?from&till  per series
    money_candles      official candles of GC repo (stock/gcc, board in the path) at 60/24 min for every pair with
                       history + 1 min for GCRP/RU000A0JW4Z1, and 1-min candles of every RUSFAR index that has them
                       (RT and N versions); written into the common lake/candles layout of dataset `candles`
CBR rate snapshots (/statistics/engines/currency/markets/selt/rates, /statistics/engines/state/rates) are collected
by forward.py `fwd_cbr` -- not here.

Plan options shared by the period datasets:
    start  selects the periods (month / year) that END on or after it; it never cuts a period: a task always covers
           its whole period from the series start (daily.py passes start=<month start> -- a year task must still
           cover the whole year when it runs for the first time). It applies only to series that already have a task
           of the dataset (or when the dataset has none yet): a series first seen by a windowed plan of a started
           dataset -- an SPFI curve that became free, a new fixing series, GC pair or RUSFAR index -- gets its whole
           history (daily.py adds those tasks as new ones), otherwise its past would never be planned.
    end    last date fetched (params `hi`); without it the task fetches up to the day it runs.
    refresh  daily increment without daily.py: tasks whose period ends on/after today-refresh (default 7 days) go
           back to pending with fresh params in one transaction (State.requeue_with). Only when `end` is not given
           (daily.py passes `end` and requeues itself, so a dry run of daily.py changes nothing); `-o refresh=0`
           disables.
The run of an open period that already has a file fetches only its tail (from the newest stored date minus
OVERLAP_DAYS) and merges it with the stored rows; closed periods are always fetched in full. Every stored row of the
tail window must come back, identified by (date, sub-key): secid (rusfar_stats), calctime + tenor (sdfi_curves),
clearing (indicative_rates), the exact bar `begin` (money_candles) -- otherwise IncompleteData.
Timestamps are naive Moscow time as ISS sends them. Every response is validated: expected block present, dates
inside the requested range, cursor TOTAL (pages_cursor), key uniqueness; a violation raises IncompleteData.
Answers without a cursor get their own completeness check: per-date endpoints (rusfar_stats, sdfi_curves) against
the RUSFAR trading calendar (an empty trading day before today is asked once more, a day still empty is written to
the file metadata `missing_trading_days`; today is not final -- the next tail run asks it again); candles ending on a
full 500-bar page are confirmed by one request after the last bar.
"""
from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..blocks import block_table, concat, rows
from ..http import AccessDenied, NotFound
from ..state import Task
from ..store import lake_file, read_meta, write_parquet
from .base import (Ctx, Dataset, IncompleteData, days, get_retry_empty, months, pages_cursor, pages_short, register,
                   today_msk)

log = logging.getLogger("moexdata.datasets.money_fx")

P = 1e9                 # priority = phase * P + order inside the phase (BACKFILL_PLAN §4)
REFRESH_DAYS = 7        # plan (without `end`) requeues tasks whose period ends on/after today - REFRESH_DAYS
OPEN_DAYS = 10          # a period that ended less than OPEN_DAYS ago is "open": its run fetches only the tail
OVERLAP_DAYS = 5        # the tail starts OVERLAP_DAYS before the newest stored date (CNY series lag 1 day, weekends)
ALIVE_DAYS = 45         # a series whose last date is this recent is alive: planned up to today
CANDLE_PAGE = 500


# ── helpers ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _date(v) -> dt.date | None:
    if v is None or v == "":
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


def _month_end(y: int, m: int) -> dt.date:
    return dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)


def _alive(till: dt.date | None, today: dt.date) -> bool:
    return till is not None and till >= today - dt.timedelta(days=ALIVE_DAYS)


def _requeue_open(ctx: Ctx, name: str, tasks: list[Task], refresh, end) -> int:
    """Daily increment without daily.py: done/failed tasks of periods ending on/after today-refresh go back to
    pending together with the params of this plan (so `hi` = None again) in ONE transaction (State.requeue_with): a
    lane that claims the task at once must not run it with the stale params of the previous plan (e.g. an old `hi`).
    Tasks still pending get the fresh params too. Skipped when `end` is given (daily.py requeues by itself)."""
    if refresh is None:
        refresh = REFRESH_DAYS if not end else 0
    if not refresh:
        return 0
    lim = today_msk() - dt.timedelta(days=int(refresh))
    sel = [t for t in tasks if (_date(t.p.get("period_end")) or dt.date.min) >= lim]
    n = 0
    for i in range(0, len(sel), 500):
        chunk = sel[i:i + 500]
        n += ctx.state.requeue_with(chunk)           # done/failed -> pending + fresh params/priority, one transaction
        keys = [t.key for t in chunk]
        pend = {r[0] for r in ctx.state.db.execute(
            f"SELECT key FROM tasks WHERE dataset=? AND status='pending' AND key IN ({','.join('?' * len(keys))})",
            [name, *keys])}
        # existing pending tasks only (new ones are inserted by the caller): fresh params (`hi`, period_end)
        ctx.state.add([t for t in chunk if t.key in pend], replace_pending=True)
    if n:
        log.info("%s: requeued %d open-period tasks for refresh", name, n)
    return n


class _Start:
    """`start` per series (see the module docstring): honoured for a series that already has a task of the dataset,
    and for every series while the dataset has no task at all (a first, windowed plan); a series first seen by a
    windowed plan of a started dataset gets its whole history. Series = task key without its last '/period' part."""

    def __init__(self, ctx: Ctx, name: str, start):
        self.name, self.start, self.fresh = name, start, []
        keys = [r[0] for r in ctx.state.db.execute("SELECT key FROM tasks WHERE dataset=?", (name,))] if start else []
        self.planned = {k.rsplit("/", 1)[0] for k in keys} if keys else None

    def __call__(self, series: str):
        if not self.start or self.planned is None or series in self.planned:
            return self.start
        if series not in self.fresh:
            self.fresh.append(series)
        return None

    def report(self) -> None:
        if self.fresh:
            log.info("%s: %d series without any task get their whole history (start %s not applied): %s", self.name,
                     len(self.fresh), self.start, ", ".join(self.fresh[:20]))


def _read(path: Path) -> pa.Table | None:
    if not path.exists():
        return None
    try:
        return pq.ParquetFile(path).read().replace_schema_metadata(None)
    except Exception as e:  # unreadable file -> full re-fetch
        log.warning("cannot read %s (%r): full re-fetch", path, e)
        return None


def _scalar(col: pa.ChunkedArray, d: dt.date) -> pa.Scalar:
    if pa.types.is_timestamp(col.type):
        return pa.scalar(dt.datetime.combine(d, dt.time()), type=col.type)
    return pa.scalar(d, type=pa.date32())


class _Tail:
    """Incremental refresh of an open period: re-fetch [start, hi], keep the stored rows outside it.
    `guard` = identities of the rows stored inside [start, hi]: (day, *keys), e.g. (tradedate, secid) or the exact
    candle `begin`. Each must come back in the re-fetch, otherwise IncompleteData (no silent loss on a glitch: a day
    that comes back with fewer secids / calculations / bars is as much a loss as a missing day)."""

    def __init__(self, path: Path, col: str, lo: dt.date, hi: dt.date, period_end: dt.date, today: dt.date,
                 keys: tuple[str, ...] = ()):
        self.col, self.keys, self.old, self.start, self.guard = col, tuple(keys), None, lo, set()
        if period_end < today - dt.timedelta(days=OPEN_DAYS):
            return                                   # closed period: full fetch
        old = _read(path)
        if old is None or old.num_rows == 0 or col not in old.column_names:
            return
        newest = _date(pc.max(old.column(col)).as_py())
        if newest is None:
            return
        self.start = max(lo, min(newest, hi, today) - dt.timedelta(days=OVERLAP_DAYS))
        c = old.column(col)
        a, b = _scalar(c, self.start), _scalar(c, hi + dt.timedelta(days=1))
        inside = pc.and_(pc.greater_equal(c, a), pc.less(c, b))
        self.old = old.filter(pc.invert(inside))
        self.guard = self._ids(old.filter(inside))

    def _ids(self, t: pa.Table) -> set[tuple]:
        if not t.num_rows or self.col not in t.column_names:
            return set()
        cols = [t.column(self.col).to_pylist()]
        cols += [t.column(k).to_pylist() if k in t.column_names else [None] * t.num_rows for k in self.keys]
        return {(_date(r[0]), *r[1:]) for r in zip(*cols)}

    def merge(self, new: pa.Table, what: str) -> pa.Table:
        lost = sorted(self.guard - self._ids(new), key=str)
        if lost:
            raise IncompleteData(f"{what}: {len(lost)} stored rows {[tuple(map(str, x)) for x in lost[:3]]} "
                                 f"missing in the refreshed tail")
        if self.old is not None and self.old.num_columns and new.num_columns:
            a, b = set(self.old.column_names), set(new.column_names)
            if a != b:     # BACKFILL_PLAN §7 "schema": new / vanished columns -> warning (concat keeps both, nulls)
                log.warning("%s: columns changed against the stored file: new %s, gone %s", what, sorted(b - a),
                            sorted(a - b))
        out = concat([x for x in (self.old, new) if x is not None and x.num_columns])
        return out.sort_by([(self.col, "ascending")]) if out.num_rows else out


def _need(t: pa.Table, what: str) -> None:
    """The expected block must be present (an empty block with columns is fine)."""
    if t.num_columns == 0:
        raise IncompleteData(f"{what}: expected block missing in the answer")


def _check_range(t: pa.Table, col: str, lo: dt.date, hi: dt.date, what: str) -> None:
    if not t.num_rows:
        return
    c = t.column(col)
    if c.null_count:
        raise IncompleteData(f"{what}: {c.null_count} rows with null {col}")
    mn, mx = _date(pc.min(c).as_py()), _date(pc.max(c).as_py())
    if mn < lo or mx > hi:
        raise IncompleteData(f"{what}: {col} {mn}..{mx} outside the requested {lo}..{hi}")


def _check_value(t: pa.Table, col: str, value, what: str) -> None:
    if not t.num_rows:
        return
    bad = {v for v in t.column(col).to_pylist() if v != value}
    if bad:
        raise IncompleteData(f"{what}: {col} values {sorted(map(str, bad))[:3]} != {value}")


def _check_unique(t: pa.Table, cols: list[str], what: str) -> None:
    if not t.num_rows:
        return
    n = t.group_by(cols).aggregate([]).num_rows
    if n != t.num_rows:
        raise IncompleteData(f"{what}: {t.num_rows - n} duplicate rows on {cols}")


def _window(first: dt.date, till: dt.date | None, today: dt.date, start, end) -> tuple[dt.date, dt.date, str | None]:
    """(first date of the series, last date to plan, `hi` param) of a series living first..till."""
    hi = today if (till is None or _alive(till, today)) else till
    if end:
        hi = min(hi, _date(end))
    return first, hi, (hi.isoformat() if end else None)


def _years(first: dt.date, hi: dt.date, start) -> list[int]:
    y0 = max(first.year, _date(start).year if start else first.year)
    return list(range(hi.year, y0 - 1, -1))                       # newest first


def _months(first: dt.date, hi: dt.date, start) -> list[tuple[int, int]]:
    lo = first
    if start:
        s = _date(start)
        lo = max(first, dt.date(s.year, s.month, 1))
    return months(lo, hi)                                         # newest first


# ── per-date endpoints: one request per calendar day, checked against the trading calendar ──────────────────────────
RUSFAR_HIST = "/history/engines/stock/markets/index/securities/RUSFAR"


async def _trading_days(ctx: Ctx, lo: dt.date, hi: dt.date) -> set[dt.date]:
    """Days RUSFAR was fixed in [lo, hi] (1 request, <= 23 rows): the money-market calendar without holidays. An empty
    per-date answer cannot tell a holiday from a lost answer; this list can. A lower bound: RUSFAR was not fixed on some
    trading days (working Saturdays 2024-04-27, 2024-12-28) -- those days are still requested, just not re-asked."""
    what = f"{RUSFAR_HIST} {lo}..{hi}"
    t = await pages_cursor(ctx, "iss", RUSFAR_HIST, {"from": lo.isoformat(), "till": hi.isoformat()}, "history")
    _need(t, what)
    _check_range(t, "tradedate", lo, hi, what)
    return set(t.column("tradedate").to_pylist()) if t.num_rows else set()


async def _fetch_days(ctx: Ctx, path: str, block: str, lo: dt.date, hi: dt.date, check=None
                      ) -> tuple[pa.Table, list[str]]:
    """Every calendar day of [lo, hi] (weekend calculations and working Saturdays exist), one request each; then every
    trading day (RUSFAR fixed) that came back empty is asked once more under another URL (`iss.only`: bypasses the
    5-second server cache). A day still empty is a gap of the source (e.g. SPFI 2022-05-16): returned in `missing`
    for the file metadata, not an error -- a permanent gap must not block the whole month forever. Today is skipped
    by this check: it is not final (RUSFAR is fixed before the statistics / the 16:00 and 18:00 curve calculations
    are published), an empty answer is no gap, and the next tail run asks the day again."""
    tables: list[pa.Table] = []
    got: set[dt.date] = set()

    async def one(d: dt.date, extra: dict) -> None:
        doc = await get_retry_empty(ctx, "iss", path, {"date": d.isoformat(), **extra}, block)
        t = block_table(doc, block)
        what = f"{path} date={d}"
        _need(t, what)
        _check_range(t, "tradedate", d, d, what)
        if check:
            check(t, what)
        if t.num_rows:
            tables.append(t)
            got.add(d)

    if lo > hi:
        return concat([]), []
    for d in days(lo, hi, newest_first=False):
        await one(d, {})
    missing, today = [], today_msk()
    for d in sorted(await _trading_days(ctx, lo, hi) - got):
        if d >= today:
            continue                        # not final yet: no second ask, no source-gap note
        await one(d, {"iss.only": block})
        if d in got:
            log.warning("%s: %s came back empty, data on the second request (false empty answer)", path, d)
        else:
            missing.append(d.isoformat())
    if missing:
        log.warning("%s: no data on trading days %s (gap of the source; kept in the file metadata)", path, missing)
    return concat(tables), missing          # re-asked days are appended last: _Tail.merge sorts by date (stable)


def _missing_meta(path: Path, tail: "_Tail", hi: dt.date, missing: list[str]) -> list[str]:
    """missing_trading_days of the file: the stored note outside the re-fetched window [tail.start, hi] + the new one."""
    old: list[str] = []
    if tail.old is not None and path.exists():
        try:
            old = [d for d in (read_meta(path).get("missing_trading_days") or [])
                   if not (tail.start.isoformat() <= d <= hi.isoformat())]
        except Exception as e:  # unreadable metadata: only the note is lost, the data is re-checked next time
            log.warning("cannot read the metadata of %s (%r)", path, e)
    return sorted(set(old) | set(missing))


# ── dated snapshots ────────────────────────────────────────────────────────────────────────────────────────────────
class _Snapshot(Dataset):
    """One reference block per plan date: lake/{name}/year={Y}/{date}.parquet (+ snapshot_date column)."""
    lane = "iss"
    path = ""
    block = ""
    key_cols: list[str] = []
    order = 0.0

    async def plan(self, ctx: Ctx, **_) -> list[Task]:
        d = today_msk().isoformat()           # a new key per day: re-planning adds a snapshot, no requeue needed
        return [self.task(d, 5e5 + self.order, date=d)]                                          # phase 0

    async def run(self, ctx: Ctx, task: Task) -> int:
        d = _date(task.p["date"])
        doc = await get_retry_empty(ctx, "iss", self.path, {}, self.block)
        t = block_table(doc, self.block)
        _need(t, self.path)
        if t.num_rows == 0:
            raise IncompleteData(f"{self.path}: empty snapshot")
        _check_unique(t, self.key_cols, self.path)
        t = t.append_column("snapshot_date", pa.array([d] * t.num_rows, type=pa.date32()))
        return write_parquet(lake_file(ctx.paths, self.name, f"year={d.year}", name=d.isoformat()), t,
                             {"dataset": self.name, "key": task.key, "src": self.path})


@register
class RusfarAttributes(_Snapshot):
    name = "rusfar_attributes"
    description = "RUSFAR family: secid -> parent index, calc mode RF-MAIN/RF-RT/RF-N (dated snapshot)"
    path = "/statistics/engines/stock/markets/index/rusfar/attributes"
    block = "attributes"
    key_cols = ["secid"]
    order = 0


@register
class SdfiCurvesList(_Snapshot):
    name = "sdfi_curves_list"
    description = "SPFI swap curves list: curveid, date_from/till, title, methodology, unit (dated snapshot)"
    path = "/sdfi/curves"
    block = "curves"
    key_cols = ["curveid"]
    order = 1


# ── RUSFAR calculation statistics (M2) ─────────────────────────────────────────────────────────────────────────────
@register
class RusfarStats(Dataset):
    name = "rusfar_stats"
    lane = "iss"
    description = "RUSFAR calculation statistics per index and day (trades, volumes, share of orders) since 2021-01-25"
    path = "/statistics/engines/stock/markets/index/rusfar"
    first = dt.date(2021, 1, 25)

    async def plan(self, ctx: Ctx, start: str | None = None, end: str | None = None, refresh=None,
                   **_) -> list[Task]:
        doc = await ctx.get("iss", self.path)
        r = rows(doc, "analytics.dates")
        first = (_date(r[0]["from"]) if r else None) or self.first
        today = today_msk()
        first, hi, hi_p = _window(first, None, today, start, end)
        out = []
        for y, m in _months(first, hi, start):
            out.append(self.task(f"{y:04d}-{m:02d}", 1 * P + 1e6 + (2100 - y) * 100 + (13 - m), year=y, month=m,
                                 lo=first.isoformat(), hi=hi_p, period_end=min(_month_end(y, m), hi).isoformat()))
        _requeue_open(ctx, self.name, out, refresh, end)
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        y, m = p["year"], p["month"]
        today = today_msk()
        hi = min(_date(p.get("hi")) or today, today, _month_end(y, m))
        lo = max(_date(p["lo"]), dt.date(y, m, 1))
        out = lake_file(ctx.paths, self.name, f"year={y}", name=f"{y:04d}-{m:02d}")
        tail = _Tail(out, "tradedate", lo, hi, _date(p["period_end"]), today, keys=("secid",))
        new, missing = await _fetch_days(ctx, self.path, "analytics", tail.start, hi)
        table = tail.merge(new, f"{self.name} {task.key}")
        if table.num_rows == 0:
            return 0
        _check_unique(table, ["tradedate", "secid"], f"{self.name} {task.key}")
        return write_parquet(out, table, {"dataset": self.name, "key": task.key, "src": self.path,
                                          "missing_trading_days": _missing_meta(out, tail, hi, missing)})


# ── SPFI swap curves (M4) ──────────────────────────────────────────────────────────────────────────────────────────
SDFI_ORDER = ["RUB-FWC-KEYRTE", "RUB-FWC-RUONIA", "RUB-DSC-CSARUB"]    # the free ones (ISS_API §8.8 #86) first
KV_SDFI = "money_fx.sdfi_access"                                     # {curveid: {"free": bool, "checked": date}}


@register
class SdfiCurves(Dataset):
    name = "sdfi_curves"
    lane = "iss"
    description = "SPFI swap curves (free ones only: probed at plan) per curve and day since 2022-05-12"

    async def plan(self, ctx: Ctx, curves: list[str] | None = None, start: str | None = None,
                   end: str | None = None, refresh=None, recheck_days: int = 30, **_) -> list[Task]:
        doc = await ctx.get("iss", "/sdfi/curves")
        lst = rows(doc, "curves")
        if not lst:
            raise IncompleteData("/sdfi/curves: empty curve list")
        today = today_msk()
        cache: dict = ctx.state.kv_get(KV_SDFI, {}) or {}
        st = _Start(ctx, self.name, start)
        want = set(curves) if curves else None
        names = sorted(x["curveid"] for x in lst)
        out, paid = [], []
        for r in lst:
            cid = r["curveid"]
            c_from, c_till = _date(r.get("date_from")), _date(r.get("date_till"))
            if (want is not None and cid not in want) or not c_from or not c_till:
                continue
            ent = cache.get(cid)
            if ent is None or (not ent["free"] and (today - _date(ent["checked"])).days >= recheck_days):
                try:     # a JSON answer = free; the paid ones answer HTML "subscribers only" (AccessDenied)
                    await ctx.get("iss", f"/sdfi/curves/{cid}", {"date": c_till.isoformat()})
                    free = True
                except (AccessDenied, NotFound):
                    free = False
                ent = cache[cid] = {"free": free, "checked": today.isoformat()}
                ctx.state.kv_set(KV_SDFI, cache)   # per probe: a network error later in the loop keeps the answers
            if not ent["free"]:
                paid.append(cid)
                continue
            first, hi, hi_p = _window(c_from, c_till, today, start, end)
            rank = SDFI_ORDER.index(cid) if cid in SDFI_ORDER else 10 + names.index(cid)
            for y, m in _months(first, hi, st(cid)):
                out.append(self.task(f"{cid}/{y:04d}-{m:02d}", 1 * P + 2e6 + rank * 1e4 + (2100 - y) * 100 + (13 - m),
                                     curveid=cid, year=y, month=m, lo=first.isoformat(), hi=hi_p,
                                     period_end=min(_month_end(y, m), hi).isoformat()))
        ctx.state.kv_set(KV_SDFI, cache)
        if paid:
            log.info("sdfi_curves: %d curves answer 'subscribers only' and are skipped: %s", len(paid),
                     ", ".join(sorted(paid)))
        st.report()
        _requeue_open(ctx, self.name, out, refresh, end)
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        cid, y, m = p["curveid"], p["year"], p["month"]
        today = today_msk()
        hi = min(_date(p.get("hi")) or today, today, _month_end(y, m))
        lo = max(_date(p["lo"]), dt.date(y, m, 1))
        path = f"/sdfi/curves/{cid}"
        out = lake_file(ctx.paths, self.name, f"curveid={cid}", f"year={y}", name=f"{y:04d}-{m:02d}")
        # guard = the full row identity: a calculation that comes back without some tenors is a loss too
        tail = _Tail(out, "tradedate", lo, hi, _date(p["period_end"]), today, keys=("calctime", "tenor"))
        new, missing = await _fetch_days(ctx, path, "curves", tail.start, hi,
                                         check=lambda t, what: _check_value(t, "curveid", cid, what))
        table = tail.merge(new, f"{self.name} {task.key}")
        if table.num_rows == 0:
            return 0
        _check_unique(table, ["tradedate", "calctime", "tenor"], f"{self.name} {task.key}")
        return write_parquet(out, table, {"dataset": self.name, "key": task.key, "src": path,
                                          "missing_trading_days": _missing_meta(out, tail, hi, missing)})


# ── fixing statistics and FX-implied O/N rates (M3) ───────────────────────────────────────────────────────────────
FIX_PATH = "/statistics/engines/currency/markets/fixing"
FIX_ORDER = ["SRATE_CNY_ON", "SRATE_USD_ON", "SRATE_EUR_ON", "SRATE_ED_ON",
             "USDFIXME", "EURFIXME", "CNYFIXME", "EURUSDFIXME"]
KV_FIX_SERIES = "money_fx.fixing_series"       # {secid: {"from": d, "till": d, "checked": d}}
KV_FIX_SAMPLED = "money_fx.fixing_sampled"     # "YYYY-MM": last complete month already sampled for discovery


def _sample_days(y: int, m: int, lo: dt.date, hi: dt.date) -> list[dt.date]:
    """Up to 3 weekdays from the 10th of the month (clamped to [lo, hi]) -- one of them is a fixing day."""
    d = max(dt.date(y, m, 10), lo)
    out = []
    while len(out) < 3 and d <= min(hi, _month_end(y, m)):
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    if not out and lo <= hi and lo.year == y and lo.month == m:
        out = [lo]
    return out


async def fixing_discover(ctx: Ctx, full: bool = False) -> dict[str, str]:
    """All series of /statistics/engines/currency/markets/fixing: the per-date answer lists every series of that date.
    One sampled date per month (2013-03 ...), incremental through kv (only new months are sampled on later plans).
    Returns {secid: first date seen}."""
    known: dict = ctx.state.kv_get(KV_FIX_SERIES, {}) or {}
    seen: dict[str, str] = {s: v.get("from") or "" for s, v in known.items()}

    def add(doc):
        for r in rows(doc, "history"):
            s = r.get("secid")
            if s and (s not in seen or (r.get("tradedate") or "") < (seen[s] or "9999")):
                seen[s] = r.get("tradedate") or ""

    doc = await ctx.get("iss", FIX_PATH)
    add(doc)
    dr = rows(doc, "history.dates")
    if not dr:
        raise IncompleteData(f"{FIX_PATH}: no history.dates block")
    m_from, m_till = _date(dr[0]["from"]), _date(dr[0]["till"])
    # every series alive on the newest date (get_retry_empty: a slow empty page must not hide a month's series)
    add(await get_retry_empty(ctx, "iss", FIX_PATH, {"date": m_till.isoformat()}, "history"))
    sampled = None if full else ctx.state.kv_get(KV_FIX_SAMPLED)
    lo = m_from
    if sampled:
        sy, sm = map(int, sampled.split("-"))
        lo = max(m_from, _month_end(sy, sm) + dt.timedelta(days=1))
    last_complete = sampled
    for y, m in months(lo, m_till, newest_first=False):
        for d in _sample_days(y, m, m_from, m_till):
            doc = await get_retry_empty(ctx, "iss", FIX_PATH, {"date": d.isoformat()}, "history")
            if rows(doc, "history"):
                add(doc)
                break
        if (y, m) < (m_till.year, m_till.month):
            last_complete = f"{y:04d}-{m:02d}"
    if last_complete:
        ctx.state.kv_set(KV_FIX_SAMPLED, last_complete)
    return seen


@register
class FixingStats(Dataset):
    name = "fixing_stats"
    lane = "iss"
    description = "MOEX fixing statistics (USD/EUR/CNY...FIXME since 2013-03) and FX-implied O/N rates SRATE_*_ON"

    async def plan(self, ctx: Ctx, secids: list[str] | None = None, start: str | None = None,
                   end: str | None = None, refresh=None, rediscover: bool = False, recheck_days: int = 30,
                   **_) -> list[Task]:
        today = today_msk()
        series = list(secids) if secids else sorted(await fixing_discover(ctx, full=bool(rediscover)))
        cache: dict = ctx.state.kv_get(KV_FIX_SERIES, {}) or {}
        st = _Start(ctx, self.name, start)
        out = []
        for s in series:
            ent = cache.get(s)
            # alive series: every plan; dead ones: every recheck_days (a revived series gets its new years)
            stale = ent is not None and (today - (_date(ent.get("checked")) or dt.date.min)).days >= recheck_days
            if ent is None or stale or _alive(_date(ent.get("till")), today) or not ent.get("from"):
                doc = await ctx.get("iss", f"{FIX_PATH}/{s}", {"from": today.isoformat(), "till": today.isoformat()})
                dr = rows(doc, "history.dates")
                if dr and dr[0].get("from"):
                    ent = cache[s] = {"from": dr[0]["from"], "till": dr[0]["till"], "checked": today.isoformat()}
                elif ent and ent.get("from"):
                    log.warning("fixing_stats: no history.dates for %s, the cached range is kept", s)
                else:
                    log.warning("fixing_stats: no history.dates for %s, skipped", s)
                    continue
            first, hi, hi_p = _window(_date(ent["from"]), _date(ent["till"]), today, start, end)
            rank = FIX_ORDER.index(s) if s in FIX_ORDER else 20 + series.index(s)
            base = 1 * P + 3e6 if s.startswith("SRATE") else 4 * P + 1e6     # money-market rate vs FX fixing
            for y in _years(first, hi, st(s)):
                out.append(self.task(f"{s}/{y}", base + rank * 1e4 + (2100 - y) * 10, secid=s, year=y,
                                     lo=first.isoformat(), hi=hi_p, period_end=min(dt.date(y, 12, 31), hi).isoformat()))
        ctx.state.kv_set(KV_FIX_SERIES, cache)
        st.report()
        _requeue_open(ctx, self.name, out, refresh, end)
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        s, y = p["secid"], p["year"]
        today = today_msk()
        lo = max(_date(p["lo"]), dt.date(y, 1, 1))
        hi = min(_date(p.get("hi")) or today, today, dt.date(y, 12, 31))
        if lo > hi:
            return 0
        path = f"{FIX_PATH}/{s}"
        out = lake_file(ctx.paths, self.name, f"secid={s}", name=str(y))
        tail = _Tail(out, "tradedate", lo, hi, _date(p["period_end"]), today)
        t = await pages_cursor(ctx, "iss", path, {"from": tail.start.isoformat(), "till": hi.isoformat()}, "history")
        what = f"{path} {tail.start}..{hi}"
        _need(t, what)
        _check_range(t, "tradedate", tail.start, hi, what)
        _check_value(t, "secid", s, what)
        table = tail.merge(t, what)
        if table.num_rows == 0:
            return 0
        _check_unique(table, ["tradedate"], f"{self.name} {task.key}")
        return write_parquet(out, table, {"dataset": self.name, "key": task.key, "src": path})


# ── indicative FX rates of the derivatives market (M3) ────────────────────────────────────────────────────────────
IND_PATH = "/statistics/engines/futures/markets/indicativerates/securities"
IND_ORDER = ["USD/RUB", "EUR/RUB", "CNY/RUB"]


@register
class IndicativeRates(Dataset):
    name = "indicative_rates"
    lane = "iss"
    description = "indicative FX rates of the derivatives market (tc 14:00, mc 19:00/18:45), 20 pairs since 2013-06-05"

    async def plan(self, ctx: Ctx, pairs: list[str] | None = None, start: str | None = None,
                   end: str | None = None, refresh=None, **_) -> list[Task]:
        doc = await ctx.get("iss", IND_PATH)
        lst = rows(doc, "securities.list")
        if not lst:
            raise IncompleteData(f"{IND_PATH}: no securities.list block")
        today = today_msk()
        names = sorted(r["secid"] for r in lst)
        st = _Start(ctx, self.name, start)
        out = []
        for r in lst:
            pair, f, t = r["secid"], _date(r.get("from")), _date(r.get("till"))
            if (pairs and pair not in pairs) or not f or not t:
                continue
            first, hi, hi_p = _window(f, t, today, start, end)
            rank = IND_ORDER.index(pair) if pair in IND_ORDER else 10 + names.index(pair)
            for y in _years(first, hi, st(pair)):
                out.append(self.task(f"{pair}/{y}", 4 * P + 2e6 + rank * 1e4 + (2100 - y) * 10, pair=pair, year=y,
                                     lo=first.isoformat(), hi=hi_p, period_end=min(dt.date(y, 12, 31), hi).isoformat()))
        st.report()
        _requeue_open(ctx, self.name, out, refresh, end)
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        pair, y = p["pair"], p["year"]
        today = today_msk()
        lo = max(_date(p["lo"]), dt.date(y, 1, 1))
        hi = min(_date(p.get("hi")) or today, today, dt.date(y, 12, 31))
        if lo > hi:
            return 0
        path = f"{IND_PATH}/{pair}"            # 'USD/RUB' is two path segments -- that is how ISS addresses it
        out = lake_file(ctx.paths, self.name, f"pair={pair.replace('/', '_')}", name=str(y))
        tail = _Tail(out, "tradedate", lo, hi, _date(p["period_end"]), today, keys=("clearing",))
        t = await pages_cursor(ctx, "iss", path, {"from": tail.start.isoformat(), "till": hi.isoformat()},
                               "securities")
        what = f"{path} {tail.start}..{hi}"
        _need(t, what)
        _check_range(t, "tradedate", tail.start, hi, what)
        _check_value(t, "secid", pair, what)
        table = tail.merge(t, what)
        if table.num_rows == 0:
            return 0
        _check_unique(table, ["tradedate", "tradetime", "clearing"], f"{self.name} {task.key}")
        return write_parquet(out, table, {"dataset": self.name, "key": task.key, "src": path})


# ── OTC FX indicators (M3; archive 2024-06-11 ... 2025-12-12) ─────────────────────────────────────────────────────
OTC_LISTING = "/history/engines/currency/markets/otcindices/listing"


@register
class OtcIndices(Dataset):
    name = "otcindices"
    lane = "iss"
    description = "OTC FX indicators USD/EUR/CNY RUB TOM (COTF fixings, COTR quotes) -- the only USD/EUR OHLC " \
                  "during the 2024-06 ... 2026-02 exchange halt"

    async def plan(self, ctx: Ctx, refresh=None, end: str | None = None, **_) -> list[Task]:
        doc = await ctx.get("iss", OTC_LISTING, {"limit": 1000})
        today = today_msk()
        out = []
        if not rows(doc, "securities"):          # an archive may be removed one day: warn, do not fail every plan
            log.warning("%s: empty listing, nothing planned", OTC_LISTING)
        for i, r in enumerate(sorted(rows(doc, "securities"), key=lambda r: (r["BOARDID"], r["SECID"]))):
            f, t = _date(r.get("history_from")), _date(r.get("history_till"))
            if not f:
                continue                          # COTB (order books): no history
            till = (today if (t is None or _alive(t, today)) else t).isoformat()     # no till = alive
            # from/till: the period daily.py sees (task_period) -- a dead series never falls into its window
            out.append(self.task(f"{r['BOARDID']}/{r['SECID']}", 4 * P + 3e6 + i, board=r["BOARDID"],
                                 secid=r["SECID"], lo=f.isoformat(), period_end=till, **{"from": f.isoformat(),
                                                                                          "till": till}))
        _requeue_open(ctx, self.name, out, refresh, end)
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        b, s = p["board"], p["secid"]
        lo, hi = _date(p["lo"]), today_msk()
        path = f"/history/engines/currency/markets/otcindices/boards/{b}/securities/{s}"
        t = await pages_cursor(ctx, "iss", path, {"from": lo.isoformat(), "till": hi.isoformat()}, "history")
        what = f"{path} {lo}..{hi}"
        _need(t, what)
        _check_range(t, "tradedate", lo, hi, what)
        _check_value(t, "secid", s, what)
        _check_value(t, "boardid", b, what)
        _check_unique(t, ["tradedate"], what)
        if t.num_rows == 0:
            return 0
        return write_parquet(lake_file(ctx.paths, self.name, f"board={b}", name=s), t,
                             {"dataset": self.name, "key": task.key, "src": path})


# ── candles: GC repo and RUSFAR real-time indices (M1, M2) ────────────────────────────────────────────────────────
GC_1MIN = ["GCRP:RU000A0JW4Z1"]               # T1 (ASSET_UNIVERSE §9.2): GC bonds O/N
GC_BOARD_ORDER = ["GCRP", "PSGC", "GCOW", "GCSW", "GCOM", "GCTM", "GYRP", "PYGC", "FRPO", "FATM"]
RUSFAR_T1 = ["RUSFARRT", "RUSFAR1WRT"]        # T1 real-time; every other MMIX index with 1-min borders is T2


async def _candle_pages(ctx: Ctx, path: str, params: dict) -> pa.Table:
    """pages_short (500 bars a page, no cursor) + a check of its only blind spot: the loop ends on the first page
    shorter than 500, so a lost (empty / body-less) page in the middle ends it silently with a multiple of 500 bars.
    Then one more request from the second after the last bar (another URL: no 5-second server cache) must be empty.
    Costs a request in 1 of 500 tasks."""
    t = await pages_short(ctx, "iss", path, params, "candles", CANDLE_PAGE)
    if t.num_rows and t.num_rows % CANDLE_PAGE == 0 and "begin" in t.column_names:
        last = pc.max(t.column("begin")).as_py()
        after = (last + dt.timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        doc = await ctx.get("iss", path, {**params, "from": after, "start": 0})
        more = block_table(doc, "candles")
        if more.num_columns == 0 or more.num_rows:
            raise IncompleteData(f"{path} {params}: {t.num_rows} bars end on a full page and the answer from {after} "
                                 f"is {'not JSON' if more.num_columns == 0 else f'{more.num_rows} more bars'}")
    return t


async def _listing(ctx: Ctx, engine: str, market: str) -> list[dict]:
    out, start = [], 0
    while True:
        doc = await ctx.get("iss", f"/history/engines/{engine}/markets/{market}/listing", {"limit": 1000,
                                                                                            "start": start})
        rs = rows(doc, "securities")
        out += rs
        if len(rs) < 1000:
            return out
        start += len(rs)


@register
class MoneyCandles(Dataset):
    """Plans candles that the `candles` universes cannot express (GC repo needs the board in the path; RUSFAR RT
    indices are not in index_core) and writes them into the same lake/candles layout, so the catalog sees one
    `candles` table."""
    name = "money_candles"
    lane = "iss"
    description = "official candles of GC repo (60/24, GCRP O/N 1 min) and RUSFAR RT/N indices (1 min) -> lake/candles"

    async def plan(self, ctx: Ctx, groups: list[str] | None = None, only: list[str] | None = None,
                   gc_1min: list[str] | None = None, gc_intervals: list[int] | None = None,
                   start: str | None = None, end: str | None = None, refresh=None, **_) -> list[Task]:
        groups = groups or ["gcc", "rusfar"]
        gc_1min = set(gc_1min if gc_1min is not None else GC_1MIN)
        gc_iv = list(gc_intervals or [60, 24])
        today = today_msk()
        out: list[Task] = []
        st = _Start(ctx, self.name, start)

        def add(engine, market, board, secid, iv, f, t, base, rank):
            first, hi, _ = _window(f, t, today, start, end)
            for y in _years(first, hi, st(f"{engine}/{market}/{board or 'ALL'}/{secid}/{iv}")):
                ivo = {1: 0, 10: 1, 60: 2}.get(iv, 3)
                out.append(self.task(f"{engine}/{market}/{board or 'ALL'}/{secid}/{iv}/{y}",
                                     base + rank * 1e4 + (2100 - y) * 10 + ivo, engine=engine, market=market,
                                     board=board, secid=secid, interval=iv, year=y,
                                     period_end=min(dt.date(y, 12, 31), hi).isoformat()))

        if "gcc" in groups:
            pairs = [r for r in await _listing(ctx, "stock", "gcc") if r.get("history_from")]
            if not pairs:        # 91 pairs with history since 2016: an empty listing is a glitch, not "no GC repo"
                raise IncompleteData("/history/engines/stock/markets/gcc/listing: no pair with history")
            pairs.sort(key=lambda r: (GC_BOARD_ORDER.index(r["BOARDID"]) if r["BOARDID"] in GC_BOARD_ORDER else 99,
                                      r["BOARDID"], r["SECID"]))
            for i, r in enumerate(pairs):
                b, s = r["BOARDID"], r["SECID"]
                if only and s not in only and f"{b}:{s}" not in only:
                    continue
                f, t = _date(r["history_from"]), _date(r["history_till"]) or today
                if f"{b}:{s}" in gc_1min:                        # M1: GC O/N 1 min -- phase 1
                    add("stock", "gcc", b, s, 1, f, t, 1 * P + 4e6, 0)
                for iv in gc_iv:     # 60/24 of every pair: phase 2 "completeness of wave 1" (like S4 / B8)
                    add("stock", "gcc", b, s, iv, f, t, 2 * P + 6e6, i / 10)
        if "rusfar" in groups:
            mmix = sorted({r["SECID"] for r in await _listing(ctx, "stock", "index")
                           if str(r.get("BOARDID", "")).upper() == "MMIX"})
            if not mmix:
                raise IncompleteData("/history/engines/stock/markets/index/listing: no MMIX index")
            for i, s in enumerate(mmix):
                if only and s not in only:
                    continue
                doc = await ctx.get("iss", f"/engines/stock/markets/index/securities/{s}/candleborders")
                for r in rows(doc, "borders"):
                    if r.get("interval") != 1:
                        continue
                    f, t = _date(r["begin"]), _date(r["end"])
                    if f and t:
                        t1 = s in RUSFAR_T1
                        add("stock", "index", None, s, 1, f, t, 1 * P + (4e6 if t1 else 5e6),
                            (1 + RUSFAR_T1.index(s)) if t1 else i)
        st.report()
        _requeue_open(ctx, self.name, out, refresh, end)
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        board = f"/boards/{p['board']}" if p.get("board") else ""
        path = f"/engines/{p['engine']}/markets/{p['market']}{board}/securities/{p['secid']}/candles"
        y, iv = p["year"], p["interval"]
        today = today_msk()
        y_lo, y_hi = dt.date(y, 1, 1), dt.date(y, 12, 31)
        out = lake_file(ctx.paths, "candles", f"interval={iv}", f"engine={p['engine']}", f"market={p['market']}",
                        f"board={p.get('board') or 'ALL'}", f"secid={p['secid']}", name=str(y))
        tail = _Tail(out, "begin", y_lo, y_hi, _date(p["period_end"]), today, keys=("begin",))
        t = await _candle_pages(ctx, path, {"interval": iv, "from": tail.start.isoformat(), "till": y_hi.isoformat()})
        what = f"{path} interval={iv} {tail.start}..{y_hi}"
        _need(t, what)
        _check_range(t, "begin", tail.start, y_hi, what)
        table = tail.merge(t, what)
        if table.num_rows == 0:
            return 0
        _check_unique(table, ["begin"], f"{self.name} {task.key}")
        return write_parquet(out, table, {"dataset": self.name, "key": task.key, "src": path, "interval": iv})
