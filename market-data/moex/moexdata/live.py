"""Intraday live collector: order books (L2) and board-level marketdata (L1) snapshots during trading hours.

    python -m moexdata.live [--root R] [--rate 1.0] [--ob-interval 30] [--l1-interval 15] [--options-interval 300]
                            [--top-shares 10] [--top-futures 10] [--top-books] [--top-interval 30]
                            [--flush-every 60] [--closed-probe 600] [--once] [--ignore-hours]

What it does (BACKFILL_PLAN §5, forward-only: ISS has no order-book history at all):
- L2, whole boards: /iss/engines/{e}/markets/{m}/boards/{b}/orderbook (apim, token) every --ob-interval s. One answer
  holds the book of EVERY security of the board: TQBR ~320 shares and funds x 10x10 levels (~5 900 rows), RFUD ~500
  futures x 20x20 levels (~14 400 rows), TQTY (CNY funds). It replaces per-security requests for the top-10 shares /
  top-10 futures (same depth, 3 requests instead of 20). Bond boards answer HTML ("subscribers only") -> not polled.
- L2, per security (fallback): /iss/engines/.../boards/{b}/securities/{s}/orderbook for the top-N shares of TQBR (by
  the last day's VALUE, funds excluded) and the front contract of the top-N FORTS assets -- only if the board-level
  book is refused (AccessDenied) or with --top-books.
- L1: /iss/engines/{e}/markets/{m}/boards/{b}/securities?iss.only=marketdata every --l1-interval s for TQBR, TQTY,
  TQOB, TQCB, RFUD, CETS (funds moved from TQTF/TQIF to TQBR on 2026-06-22); options board ROPD (~38 000 series)
  every --options-interval s. A board that answers HTML is switched off for the day.
- only while the market is open: /iss/engines/{stock,futures,currency} timetable + dailytable (holidays, cancelled
  weekend sessions, working Saturdays) and the FORTS session_schedule (exact intervals incl. weekend sessions), with
  clamps stock/currency 06:45-23:51, weekends 09:45-19:05. While closed, the L1 jobs still probe every
  --closed-probe s; if a probe finds changed rows the market is treated as open for 20 minutes (catches sessions the
  calendar does not know -- dailytable only shows the past).
- dedup: a book row set is stored only for securities whose (max SEQNUM, max UPDATETIME) changed; an L1 row only when
  (SEQNUM, UPDATETIME) of its (SECID, BOARDID) changed -- a closed / quiet market writes nothing.
- output: hourly Parquet files, rewritten atomically every --flush-every s (a crash loses at most that much):
      lake/live/orderbook/engine={e}/market={m}/board={b}/date={D}/{HH}.parquet
      lake/live/marketdata/engine={e}/market={m}/board={b}/date={D}/{HH}.parquet
  every row carries snapshot_ts (naive Moscow time of the answer; HH = hour of snapshot_ts) and `delayed`: True when
  the answer was the anonymous view (x-micexpassport-marker 'denied': the token does not cover the board -- TQOB,
  TQCB, CETS, checked 2026-09-27) -- ISS then shows the market as of 15 minutes ago, so use UPDATETIME/SYSTIME, not
  snapshot_ts, as the market time of such rows; the trading hours of a delayed board are shifted by the delay (its
  last 15 minutes are still polled);
- one process per root (lock state/live.lock), its own rate budget (<= 1 request/s on apim, token bucket, no burst;
  the defaults use ~0.5 request/s);
- stop gracefully: create <root>/state/stop-live (or Ctrl+C) -- buffers are flushed before exit;
- apim 401 (token expired / revoked): every job pauses for 10 minutes (one error line per pause, no request storm);
  a failed hour-file rewrite never stops the collector: an I/O error is retried at the next flush, any other error
  writes the new rows to a side file {HH}-{epoch}-{i}.parquet in the same folder;
- network resets (VPN reconnects): the HTTP client recovers by itself (http.py, aio.py); if there is still no HTTP
  answer after NET_DEAD_S the process exits with code 3 and the scheduler's 15-minute re-check starts it again;
- --once: one pass over every job ignoring the hours (tests / smoke check on the current, possibly stale, snapshot).
The calendar and the universe (top shares / futures) are reloaded at the first check after 05:00 MSK each day; the
universe is kept in state/live_universe.json (fallback when the API is unavailable at selection time).
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from . import aio
from .blocks import block_table, concat, rows
from .config import Paths, paths as get_paths
from .http import AccessDenied, Client, NotFound, TokenRejected, TransientError
from .runner import LaneLock, setup_logging
from .store import lake_file, write_parquet

log = logging.getLogger("moexdata.live")

MAX_RATE = 1.0
SHARE_TYPES = {"1", "2", "D"}          # common, preferred, depositary receipt (TQBR funds excluded)
# (engine, market, board, calendar market) -- L1 boards and whole-board L2 books
L1_BOARDS = [("stock", "shares", "TQBR", "shares"), ("stock", "shares", "TQTY", "shares"),
             ("stock", "bonds", "TQOB", "bonds"), ("stock", "bonds", "TQCB", "bonds"),
             ("futures", "forts", "RFUD", "forts"), ("currency", "selt", "CETS", "selt")]
OPTIONS_BOARD = ("futures", "options", "ROPD", "forts")
BOOK_BOARDS = [("stock", "shares", "TQBR", "shares"), ("stock", "shares", "TQTY", "shares"),
               ("futures", "forts", "RFUD", "forts")]
ENGINE_OF = {"shares": "stock", "bonds": "stock", "forts": "futures", "selt": "currency"}
DAY_START = dt.time(5, 0)              # the universe/calendar of a new day are loaded after this time
OPEN, CLOSE = dt.time(6, 45), dt.time(23, 51)
WEEKEND_OPEN, WEEKEND_CLOSE = dt.time(9, 45), dt.time(19, 5)
STALL_S = 900                          # open market, no new row on a board for this long = a stalled feed (warn)
STALL_REPEAT_S = 3600
STALL_THIN_S = 4 * 3600                # TQTY (CNY funds) prints a few times an hour: 15 min of silence is normal there
THIN_BOARDS = {"TQTY"}
OVERRIDE_S = 1200                     # a closed-market probe that sees changes opens the market for 20 min
ANON_DELAY = dt.timedelta(minutes=15)  # the anonymous view (marker 'denied') lags the market by 15 minutes
TOKEN_PAUSE_S = 600                    # apim 401: all jobs pause this long
NET_DEAD_S = 900                       # no HTTP answer for this long, only network errors: exit 3, the scheduler restarts
NET_DEAD_STREAK = 6                    # ... and at least this many network errors in a row (not just a quiet night)
FALLBACK_SHARES = ["SBER", "GAZP", "LKOH", "T", "YDEX", "ROSN", "OZON", "PLZL", "GMKN", "VTBR"]


def now_msk() -> dt.datetime:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).replace(tzinfo=None)


def _t(v) -> dt.time | None:
    if not v:
        return None
    try:
        return dt.time.fromisoformat(str(v)[:8])
    except ValueError:
        return None


def _dtm(v) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


# ── calendar ────────────────────────────────────────────────────────────────────────────────────────────────────────
class Calendar:
    """Is a market open now? timetable (weekly template) + dailytable (exceptions) of /iss/engines/{e}; for FORTS the
    exact session_schedule when it covers today. Clamps: 06:45-23:51, weekends (unless an explicit working day)
    09:45-19:05. Bonds trade in weekend sessions too (TQCB trades on Saturday 2026-09-26)."""

    ENGINES = ("stock", "futures", "currency")

    def __init__(self):
        self.timetable: dict[str, dict[int, dict]] = {}
        self.daily: dict[str, dict[str, dict]] = {}
        self.schedule: list[dict] = []
        self.loaded: dt.date | None = None

    async def refresh(self, client: Client) -> None:
        for e in self.ENGINES:
            doc = await client.get(f"/engines/{e}")
            tt = rows(doc, "timetable")
            if not tt:
                raise TransientError(f"/engines/{e}: no timetable")
            self.timetable[e] = {int(r["week_day"]): r for r in tt}
            self.daily[e] = {str(r["date"]): r for r in rows(doc, "dailytable")}
            if e == "futures":
                self.schedule = rows(doc, "session_schedule")
        self.loaded = now_msk().date()

    def _day(self, engine: str, d: dt.date) -> tuple[bool, dt.time | None, dt.time | None, bool]:
        """(is_work_day, start, stop, explicit exception)"""
        r = self.daily.get(engine, {}).get(d.isoformat())
        explicit = r is not None
        if r is None:
            r = self.timetable.get(engine, {}).get(d.isoweekday())
        if r is None:
            return d.isoweekday() <= 5, None, None, False
        return bool(r.get("is_work_day")), _t(r.get("start_time")), _t(r.get("stop_time")), explicit

    def _schedule_today(self, now: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]] | None:
        iv = []
        for r in self.schedule:
            a, b = _dtm(r.get("time_from")), _dtm(r.get("time_till"))
            if a and b and a.date() == now.date() and "clearing" not in str(r.get("type")):
                iv.append((a - dt.timedelta(minutes=1), b + dt.timedelta(minutes=1)))
        return iv or None

    def is_open(self, market: str, now: dt.datetime | None = None) -> bool:
        now = now or now_msk()
        engine = ENGINE_OF.get(market, "stock")
        work, start, stop, explicit = self._day(engine, now.date())
        if not work:
            return False
        if engine == "futures":
            iv = self._schedule_today(now)
            if iv is not None:
                return any(a <= now <= b for a, b in iv)
        lo = max(start or OPEN, OPEN if engine != "futures" else dt.time(0))
        hi = min(stop or CLOSE, CLOSE)
        if now.isoweekday() >= 6 and not explicit:
            lo, hi = max(lo, WEEKEND_OPEN), min(hi, WEEKEND_CLOSE)
        return lo <= now.time() <= hi


# ── universe (per-security fallback books) ──────────────────────────────────────────────────────────────────────────
async def _last_history_date(client: Client, path: str) -> str:
    r = rows(await client.get(path), "dates")
    if not r or not r[0].get("till"):
        raise TransientError(f"{path}: no dates")
    return str(r[0]["till"])


async def select_universe(client: Client, top_shares: int, top_futures: int, today: dt.date) -> dict:
    """Top shares of TQBR and front-month contracts of the top FORTS assets by VALUE of the last history day."""
    d_sh = await _last_history_date(client, "/history/engines/stock/markets/shares/boards/TQBR/dates")
    hist = rows(await client.get("/history/engines/stock/markets/shares/boards/TQBR/securities",
                                 {"date": d_sh, "sort_column": "VALUE", "sort_order": "desc", "limit": 100,
                                  "history.columns": "SECID,VALUE"}), "history")
    sec = rows(await client.get("/engines/stock/markets/shares/boards/TQBR/securities",
                                {"iss.only": "securities", "securities.columns": "SECID,SECTYPE"}), "securities")
    types = {r["SECID"]: str(r.get("SECTYPE")) for r in sec}
    shares = [r["SECID"] for r in hist if types.get(r["SECID"]) in SHARE_TYPES][:top_shares]

    d_fo = await _last_history_date(client, "/history/engines/futures/markets/forts/dates")
    hist = rows(await client.get("/history/engines/futures/markets/forts/securities",
                                 {"date": d_fo, "sort_column": "VALUE", "sort_order": "desc", "limit": 100,
                                  "history.columns": "SECID,ASSETCODE,VALUE"}), "history")
    sec = rows(await client.get("/engines/futures/markets/forts/securities",
                                {"iss.only": "securities",
                                 "securities.columns": "SECID,BOARDID,ASSETCODE,LASTTRADEDATE"}), "securities")
    live = {r["SECID"]: r for r in sec if str(r.get("LASTTRADEDATE") or "9999") >= today.isoformat()}
    futures, assets = [], set()
    for r in hist:
        s = live.get(r["SECID"])
        asset = (s or {}).get("ASSETCODE") or r.get("ASSETCODE")
        if s is None or asset in assets:
            continue
        assets.add(asset)
        futures.append({"secid": r["SECID"], "board": s.get("BOARDID") or "RFUD", "asset": asset})
        if len(futures) >= top_futures:
            break
    if not shares or not futures:
        raise TransientError(f"universe selection returned shares={shares} futures={futures}")
    return {"date": today.isoformat(), "shares": shares, "futures": futures,
            "source": {"shares_history_date": d_sh, "futures_history_date": d_fo}}


# ── hourly Parquet store ────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class _Buf:
    path: Path
    table: pa.Table | None = None          # everything already in the file
    new: list = field(default_factory=list)
    rows_new: int = 0


class HourStore:
    """Rows are buffered per (kind, partition, date, hour); flush() rewrites each dirty hour file atomically with the
    rows it already had plus the new ones (Parquet has no append). A restart in the same hour reloads the file."""

    def __init__(self, p: Paths):
        self.p = p
        self.bufs: dict[tuple, _Buf] = {}
        self.written = 0

    def path(self, kind: str, parts: tuple, d: dt.date, hour: int) -> Path:
        return lake_file(self.p, "live", kind, *parts, f"date={d.isoformat()}", name=f"{hour:02d}")

    def add(self, kind: str, parts: tuple, ts: dt.datetime, table: pa.Table) -> None:
        key = (kind, parts, ts.date(), ts.hour)
        buf = self.bufs.get(key)
        if buf is None:
            path = self.path(kind, parts, ts.date(), ts.hour)
            buf = _Buf(path, pq.read_table(path) if path.exists() else None)
            self.bufs[key] = buf
        buf.new.append(table)
        buf.rows_new += table.num_rows

    def flush(self, now: dt.datetime | None = None, final: bool = False) -> int:
        now = now or now_msk()
        n = 0
        for key, buf in list(self.bufs.items()):
            if buf.new:
                try:
                    table = concat(([buf.table] if buf.table is not None else []) + buf.new)
                    write_parquet(buf.path, table, {"dataset": f"live/{key[0]}", "rows": table.num_rows})
                except OSError as e:          # e.g. the file is open in a reader on Windows: keep, retry next flush
                    log.warning("flush %s failed (%s); will retry", buf.path, e)
                    continue
                except Exception as e:        # e.g. a schema conflict with the hour file: never stop the collector
                    n += self._spill(key, buf, e)
                    continue
                n += buf.rows_new
                buf.table, buf.new, buf.rows_new = table, [], 0
            if final or (key[2], key[3]) < (now.date(), now.hour):
                if not buf.new:
                    del self.bufs[key]         # past hour, flushed: release the memory
        self.written += n
        return n

    def _spill(self, key: tuple, buf: _Buf, err: Exception) -> int:
        """The hour file cannot take the new rows: write every buffered answer to its own side file (one answer is
        always self-consistent) so nothing is lost and the loop goes on. Returns the rows written."""
        stamp, n = int(time.time()), 0
        keep = []
        for i, t in enumerate(buf.new):
            side = buf.path.with_name(f"{buf.path.stem}-{stamp}-{i}.parquet")
            try:
                n += write_parquet(side, t, {"dataset": f"live/{key[0]}", "rows": t.num_rows, "side_file": True})
            except Exception as e2:            # noqa: BLE001 -- logged; the answer stays buffered for the next flush
                log.error("side file %s failed too: %r", side, e2)
                keep.append(t)
        log.error("flush %s failed (%r): %d new rows written to side files", buf.path, err, n)
        buf.new, buf.rows_new = keep, sum(t.num_rows for t in keep)
        return n

    def latest(self, kind: str, parts: tuple) -> pa.Table | None:
        """The most recent hour file of a partition (to prime dedup state after a restart)."""
        base = self.p.lake / "live" / kind
        for part in parts:
            base = base / part
        files = sorted(base.glob("date=*/*.parquet"))
        return pq.read_table(files[-1]) if files else None


# ── jobs ────────────────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Job:
    kind: str                 # 'marketdata' (board L1) | 'books' (board L2) | 'orderbook' (one security's L2)
    engine: str
    market: str
    board: str
    cal: str                  # calendar market: shares | bonds | forts | selt
    secid: str | None
    interval: float
    last: dict = field(default_factory=dict)   # dedup state, shared by the jobs writing the same partition
    next_due: float = 0.0
    last_probe: float = -1e18
    disabled: bool = False
    delay: dt.timedelta = dt.timedelta(0)      # ANON_DELAY while the board answers as the anonymous view
    last_new: float = 0.0                      # monotonic time of the last answer with new rows (stall detector)
    stall_at: float = -1e18

    @property
    def store(self) -> str:
        return "marketdata" if self.kind == "marketdata" else "orderbook"

    @property
    def block(self) -> str:
        return "marketdata" if self.kind == "marketdata" else "orderbook"

    @property
    def parts(self) -> tuple:
        return (f"engine={self.engine}", f"market={self.market}", f"board={self.board}")

    @property
    def path(self) -> str:
        base = f"/engines/{self.engine}/markets/{self.market}/boards/{self.board}"
        if self.kind == "books":
            return f"{base}/orderbook"
        return f"{base}/securities/{self.secid}/orderbook" if self.kind == "orderbook" else f"{base}/securities"

    @property
    def name(self) -> str:
        return f"{self.kind}:{self.market}/{self.board}/{self.secid or '*'}"


def _stamp(t: pa.Table, ts: dt.datetime, delayed: bool = False) -> pa.Table:
    t = t.append_column("snapshot_ts", pa.array([ts] * t.num_rows, type=pa.timestamp("ms")))
    return t.append_column("delayed", pa.array([delayed] * t.num_rows, type=pa.bool_()))


def _col(t: pa.Table, name: str) -> list:
    return t.column(name).to_pylist() if name in t.column_names else [None] * t.num_rows


def _keymax(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def book_keys(t: pa.Table) -> dict:
    """secid -> (max SEQNUM, max UPDATETIME) of that security's rows in a (board-level) book answer."""
    out: dict = {}
    for s, q, u in zip(_col(t, "secid"), _col(t, "seqnum"), _col(t, "updatetime")):
        k = out.get(s)
        out[s] = (q, u) if k is None else (_keymax(k[0], q), _keymax(k[1], u))
    return out


def dedup_books(t: pa.Table, last: dict) -> pa.Table:
    """Rows of the securities whose book changed since `last` (updated in place)."""
    keys = book_keys(t)
    changed = {s for s, k in keys.items() if last.get(s) != k}
    for s in changed:
        last[s] = keys[s]
    if len(changed) == len(keys):
        return t
    if not changed:
        return t.slice(0, 0)
    return t.filter(pa.array([s in changed for s in _col(t, "secid")]))


def dedup_rows(t: pa.Table, last: dict) -> pa.Table:
    """L1 rows whose (SEQNUM, UPDATETIME) changed per (SECID, BOARDID) (state updated in place)."""
    keys = list(zip(_col(t, "secid"), _col(t, "boardid")))
    vals = list(zip(_col(t, "seqnum"), _col(t, "updatetime")))
    mask = [last.get(k) != v for k, v in zip(keys, vals)]
    for k, v, m in zip(keys, vals, mask):
        if m:
            last[k] = v
    n = sum(mask)
    return t if n == t.num_rows else (t.slice(0, 0) if n == 0 else t.filter(pa.array(mask)))


def prime_state(t: pa.Table, store: str) -> dict:
    """Dedup state from the rows of the last file of a partition (rows are in time order)."""
    if store == "marketdata":
        last: dict = {}
        dedup_rows(t, last)
        return last
    per: dict = {}
    for s, ts, q, u in zip(_col(t, "secid"), _col(t, "snapshot_ts"), _col(t, "seqnum"), _col(t, "updatetime")):
        cur = per.get(s)
        if cur is None or ts > cur[0]:
            per[s] = (ts, q, u)
        elif ts == cur[0]:
            per[s] = (ts, _keymax(cur[1], q), _keymax(cur[2], u))
    return {s: (q, u) for s, (_, q, u) in per.items()}


class Collector:
    def __init__(self, p: Paths, client: Client, args):
        self.p, self.client, self.a = p, client, args
        self.cal = Calendar()
        self.store = HourStore(p)
        self.jobs: list[Job] = []
        self.dedup: dict[tuple, dict] = {}          # (store, board) -> dedup state
        self.override: dict[str, float] = {}        # calendar market -> monotonic deadline of "treat as open"
        self.day: dt.date | None = None
        self.universe: dict = {}
        self.stats = {"requests": 0, "snapshots": 0, "dedup": 0, "rows": 0, "errors": 0, "empty": 0, "probes": 0,
                      "delayed": 0}                 # delayed: snapshots stored from the anonymous 15-min view
        self.paused_until = 0.0                     # monotonic time until which apim is not asked (401)
        self.by_board: dict[str, int] = {}
        self.exit_code = 0                          # 3: gave up on a dead network (http.Client recovery did not help)

    # -- setup ---------------------------------------------------------------------------------------------------------
    def _universe_file(self) -> Path:
        return self.p.state / "live_universe.json"

    async def load_universe(self, today: dt.date) -> None:
        try:
            u = await select_universe(self.client, self.a.top_shares, self.a.top_futures, today)
            self._universe_file().write_text(json.dumps(u, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:                   # noqa: BLE001 -- any failure: the saved universe or the fallback
            f = self._universe_file()
            if f.exists():
                u = json.loads(f.read_text(encoding="utf-8"))
                log.warning("universe selection failed (%s); using the saved one of %s", e, u.get("date"))
            else:
                log.error("universe selection failed (%s) and nothing saved: fallback share list, no futures", e)
                u = {"date": None, "shares": FALLBACK_SHARES[: self.a.top_shares], "futures": []}
        self.universe = u
        log.info("universe: shares %s; futures %s", u["shares"], [f["secid"] for f in u["futures"]])

    def _job(self, kind, e, m, b, cal, secid, interval) -> Job:
        j = Job(kind, e, m, b, cal, secid, interval)
        key = (j.store, b)
        if key not in self.dedup:
            self.dedup[key] = self._prime(j)
        j.last = self.dedup[key]
        return j

    def _top_jobs(self, board: str) -> list[Job]:
        if board == "TQBR":
            return [self._job("orderbook", "stock", "shares", "TQBR", "shares", s, self.a.top_interval)
                    for s in self.universe.get("shares", [])]
        if board == "RFUD":
            return [self._job("orderbook", "futures", "forts", f.get("board") or "RFUD", "forts", f["secid"],
                              self.a.top_interval) for f in self.universe.get("futures", [])]
        return []

    def build_jobs(self) -> None:
        old = {(j.kind, j.board, j.secid): j for j in self.jobs}
        jobs = [self._job("marketdata", e, m, b, c, None, self.a.l1_interval) for e, m, b, c in L1_BOARDS]
        if self.a.options_interval > 0:
            e, m, b, c = OPTIONS_BOARD
            jobs.append(self._job("marketdata", e, m, b, c, None, self.a.options_interval))
        jobs += [self._job("books", e, m, b, c, None, self.a.ob_interval) for e, m, b, c in BOOK_BOARDS]
        if self.a.top_books:
            jobs += self._top_jobs("TQBR") + self._top_jobs("RFUD")
        t0 = time.monotonic()
        by_interval: dict[float, list[Job]] = {}
        for j in jobs:
            by_interval.setdefault(j.interval, []).append(j)
        for iv, js in by_interval.items():       # spread jobs of one interval evenly over it (no bursts)
            for i, j in enumerate(js):
                j.next_due = t0 + iv * i / len(js)
        for j in jobs:                           # keep phase / probe time / delay of jobs that survive a new day
            prev = old.get((j.kind, j.board, j.secid))
            if prev is not None:
                j.next_due, j.last_probe, j.delay = prev.next_due, prev.last_probe, prev.delay
        self.jobs = jobs

    def _prime(self, job: Job) -> dict:
        """Dedup state from the last file written for the job's partition (restart without duplicate rows)."""
        try:
            t = self.store.latest(job.store, job.parts)
        except Exception as e:                   # unreadable file: start clean
            log.warning("cannot read the last %s file: %s", job.name, e)
            return {}
        if t is None or t.num_rows == 0 or "secid" not in t.column_names:
            return {}
        return prime_state(t, job.store)

    async def new_day(self, now: dt.datetime) -> None:
        try:
            await self.cal.refresh(self.client)
        except Exception as e:
            log.warning("calendar refresh failed: %s (keeping the previous one)", e)
        await self.load_universe(now.date())
        self.build_jobs()
        self.day = now.date()

    # -- one request -------------------------------------------------------------------------------------------------
    async def run_job(self, job: Job) -> int:
        params = {"iss.only": "marketdata"} if job.kind == "marketdata" else None
        self.stats["requests"] += 1
        doc = await self.client.get(job.path, params)
        n = now_msk()
        ts = n.replace(microsecond=n.microsecond // 1000 * 1000)
        delayed = doc.get("_marker") == "denied"       # anonymous view: the market as of 15 minutes ago
        if delayed and not job.delay:
            log.warning("%s: answered as the anonymous (15 min delayed) view; rows get delayed=true", job.name)
        job.delay = ANON_DELAY if delayed else dt.timedelta(0)
        t = block_table(doc, job.block)
        if t.num_rows == 0:
            self.stats["empty"] += 1
            self._stall_check(job, False)
            return 0
        t = dedup_rows(t, job.last) if job.kind == "marketdata" else dedup_books(t, job.last)
        if t.num_rows == 0:
            self.stats["dedup"] += 1
            self._stall_check(job, False)
            return 0
        self._stall_check(job, True)
        self.store.add(job.store, job.parts, ts, _stamp(t, ts, delayed))
        self.stats["snapshots"] += 1
        if delayed:
            self.stats["delayed"] += 1
        self.stats["rows"] += t.num_rows
        key = f"{job.store}/{job.board}"
        self.by_board[key] = self.by_board.get(key, 0) + t.num_rows
        return t.num_rows

    def _stall_check(self, job: Job, got_new: bool) -> None:
        """apim once served a frozen answer (Saturday's SEQNUM/UPDATETIME) for 4.5 h of an open FORTS Sunday session and
        dedup dropped it silently: a board the calendar calls open with no new row for STALL_S is reported."""
        mono = time.monotonic()
        if got_new or not job.last_new:
            job.last_new = mono
            return
        if job.kind == "orderbook" or mono - job.last_new < (STALL_THIN_S if job.board in THIN_BOARDS else STALL_S) or mono - job.stall_at < STALL_REPEAT_S:
            return
        job.stall_at = mono
        msg = f"{job.name}: no new row for {int(mono - job.last_new) // 60} min while the market is open (stalled feed?)"
        log.warning(msg)
        self.stats["stalls"] = self.stats.get("stalls", 0) + 1
        try:
            with open(self.p.logs / "incidents.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} live {msg}\n")
        except OSError:
            pass

    async def _safe(self, job: Job) -> int:
        try:
            return await self.run_job(job)
        except AccessDenied as e:                # not in the subscription: stop asking for the day
            self.stats["errors"] += 1
            if job.kind == "orderbook":
                log.error("%s: access denied (%s); retry in 10 min", job.name, e)
                job.next_due = time.monotonic() + 600
            else:
                job.disabled = True
                log.error("%s: access denied (%s); job off for today", job.name, e)
                if job.kind == "books":
                    extra = [j for j in self._top_jobs(job.board)
                             if (j.kind, j.board, j.secid) not in {(x.kind, x.board, x.secid) for x in self.jobs}]
                    if extra:
                        log.warning("%s: falling back to %d per-security books", job.name, len(extra))
                        self.jobs += extra
        except TokenRejected as e:              # 401: nothing works until the token is renewed -- pause, log once
            self.stats["errors"] += 1
            if time.monotonic() >= self.paused_until:
                log.error("apim token rejected (%s): every job pauses %d min; renew MOEX_TOKEN in .env", e,
                          TOKEN_PAUSE_S // 60)
            self.paused_until = time.monotonic() + TOKEN_PAUSE_S
        except (TransientError, NotFound) as e:
            self.stats["errors"] += 1
            log.warning("%s: %s", job.name, e)
        except Exception as e:                   # never let one bad answer kill the collector
            self.stats["errors"] += 1
            log.exception("%s: unexpected %s", job.name, e)
        return 0

    # -- modes ---------------------------------------------------------------------------------------------------------
    async def once(self) -> dict:
        await self.new_day(now_msk())
        for job in list(self.jobs):
            if not job.disabled:
                await self._safe(job)
        self.store.flush(final=True)
        return {**self.stats, "http_requests": self.client.stats.requests, "written": self.store.written,
                "jobs": len(self.jobs), "disabled": [j.name for j in self.jobs if j.disabled],
                "by_board": self.by_board, "universe": self.universe}

    def is_open(self, cal_market: str, now: dt.datetime, mono: float) -> bool:
        return self.a.ignore_hours or self.cal.is_open(cal_market, now) or self.override.get(cal_market, 0) > mono

    async def loop(self, stop_file: Path, max_seconds: float | None = None) -> None:
        t_start = last_flush = last_report = time.monotonic()
        while not stop_file.exists():
            now = now_msk()
            if self.day != now.date() and (now.time() >= DAY_START or self.day is None):
                await self.new_day(now)
            mono = time.monotonic()
            if max_seconds and mono - t_start >= max_seconds:
                log.info("max run time reached")
                break
            if mono - last_flush >= self.a.flush_every:
                self.store.flush(now)
                last_flush = mono
            if mono - last_report >= 600:
                log.info("live: %s, http %d, written %d rows, open %s", self.stats, self.client.stats.requests,
                         self.store.written, {m: self.is_open(m, now, mono) for m in ENGINE_OF})
                last_report = mono
            if (self.client.net_streak >= NET_DEAD_STREAK and mono - self.client.last_answer >= NET_DEAD_S):
                # last resort (D-035): the client re-armed the loop and replaced its pool, still no answer
                log.error("no HTTP answer for %.0f min (%d network errors in a row, %d recoveries): exiting with "
                          "code 3 for a restart by the scheduler", (mono - self.client.last_answer) / 60,
                          self.client.net_streak, self.client.recoveries)
                self.exit_code = 3
                break
            if mono < self.paused_until:              # apim 401: wait for a renewed token
                await asyncio.sleep(min(5.0, self.paused_until - mono))
                continue
            active = [j for j in self.jobs if not j.disabled]
            if not active:
                await asyncio.sleep(1.0)
                continue
            job = min(active, key=lambda j: j.next_due)
            wait = job.next_due - mono
            if wait > 0:
                await asyncio.sleep(min(wait, 1.0))
                continue
            if not self.is_open(job.cal, now - job.delay, mono):    # a delayed board: its session, 15 min later
                if job.kind == "marketdata" and mono - job.last_probe >= self.a.closed_probe:
                    job.last_probe = mono
                    primed = bool(job.last)
                    self.stats["probes"] += 1
                    if await self._safe(job) and primed:
                        self.override[job.cal] = mono + OVERRIDE_S
                        log.warning("%s: changes while the calendar says closed -> polling %s for %d min",
                                    job.name, job.cal, OVERRIDE_S // 60)
                job.last_new = 0.0                    # the stall clock restarts when the market opens
                job.next_due = mono + 30              # closed: look again in 30 s (no request)
                continue
            await self._safe(job)
            job.next_due += job.interval
            if job.next_due <= time.monotonic():      # lagging: skip missed ticks, keep the phase, never burst
                behind = time.monotonic() - job.next_due
                job.next_due += (int(behind // job.interval) + 1) * job.interval
        if stop_file.exists():
            log.info("stop file found: stopping")


async def amain(a) -> int:
    p = get_paths(a.root)
    setup_logging(p.logs / "live.log")
    stop_file = p.state / "stop-live"
    if stop_file.exists():
        stop_file.unlink()
    rate = min(a.rate, MAX_RATE)
    with LaneLock(p.state / "live.lock"):
        # few retries, short timeout: a lost snapshot is replaced by the next one, a long retry would stall the loop
        client = Client("apim", rate=rate, max_connections=2, timeout=20, max_attempts=2)
        col = Collector(p, client, a)
        log.info("live collector start: root %s, rate %.2f req/s, books %ss, l1 %ss, options %ss%s", p.root, rate,
                 a.ob_interval, a.l1_interval, a.options_interval, " (once)" if a.once else "")
        try:
            if a.once:
                res = await col.once()
                print(json.dumps(res, default=str))
            else:
                await col.loop(stop_file, a.max_seconds)
        finally:
            try:
                col.store.flush(final=True)
            finally:
                await client.aclose()
            log.info("live collector stopped: %s, written %d rows, http %s", col.stats, col.store.written,
                     client.stats.as_dict())
    return col.exit_code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m moexdata.live", description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=None, help="data root (default MOEX_DATA_ROOT or D:\\moex_data)")
    ap.add_argument("--rate", type=float, default=MAX_RATE, help="requests/s on apim (capped at 1.0)")
    ap.add_argument("--ob-interval", type=float, default=30.0, help="whole-board order books, s")
    ap.add_argument("--l1-interval", type=float, default=15.0, help="board marketdata (L1), s")
    ap.add_argument("--options-interval", type=float, default=300.0, help="options board L1, s (0 = off)")
    ap.add_argument("--top-shares", type=int, default=10)
    ap.add_argument("--top-futures", type=int, default=10)
    ap.add_argument("--top-books", action="store_true", help="also poll the top-N books one by one")
    ap.add_argument("--top-interval", type=float, default=30.0, help="per-security books, s")
    ap.add_argument("--flush-every", type=float, default=60.0)
    ap.add_argument("--closed-probe", type=float, default=600.0, help="L1 probe interval while closed, s")
    ap.add_argument("--max-seconds", type=float, default=None, help="stop after N seconds (tests)")
    ap.add_argument("--once", action="store_true", help="one pass over all jobs, ignoring trading hours, then exit")
    ap.add_argument("--ignore-hours", action="store_true", help="poll even when the calendar says closed")
    a = ap.parse_args(argv)
    try:
        return aio.run(amain(a))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
