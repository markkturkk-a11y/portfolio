"""Index special sets (BACKFILL_PLAN I1, I5, I6) -- lane iss, anonymous iss.moex.com.

index_daily            I1  daily history of every index, every session, one file per market-session-month.
                           /iss/archives/engines/{stock,state}/markets/index/securities/monthly lists free monthly zips
                           (https://iss.moex.com{file_url}, ISS JSON with typed metadata). A closed month comes from its
                           zip (kept as-is under raw/iss_archives/...), exact duplicate rows dropped, checked against the
                           API cursor TOTAL: a month closed < 45 days ago on every calendar day (its archive may still be
                           forming; short days are re-fetched from the API and merged, API rows win), an older one on the
                           archive's last date, the last weekday and the last day of the month plus the trade dates of a
                           reference secid (per-security history, 1 request: catches a day missing mid-month); a
                           shortfall -> the whole month from the API, merged. The current month (its zip repeats rows up
                           to x7) comes from /iss/history/engines/stock/markets/index[/sessions/{s}]/securities?date=D.
                           Missing/closed archive (404 / HTML) -> the whole month from the API. A failed archive list
                           fails plan(); an empty/refused one plans every month of every session (deterministic URLs).
                           -> lake/index_daily/engine={e}/market={m}/session={total|main|morning|evening|weekend}/year={Y}/{YYYY-MM}.parquet
index_analytics        I5  indices with composition analytics: /iss/statistics/engines/stock/markets/index/analytics
                           (288: indexid, shortname, from, till) -> lake/index_analytics/analytics.parquet
                           (+ dated raw copies of the list and of /analytics/columns under raw/iss_index/)
index_tickers          I5  membership intervals per index: /analytics/{INDEX}/tickers (first/last date, gaps not shown)
                           -> lake/index_tickers/idx={INDEX}/tickers.parquet (column indexid added)
index_weights          I5  daily composition snapshots with weights for the core set: /analytics/{INDEX}?date=D&limit=500,
                           dates walked by analytics.cursor NEXT_DATE (no calendar needed)
                           -> lake/index_weights/idx={INDEX}/year={Y}/{YYYY-MM}.parquet
index_weights_monthly  E3  the first snapshot of every month for the other indices (phase 7, BACKFILL_PLAN §4)
                           -> lake/index_weights_monthly/idx={INDEX}/{Y}.parquet
index_calcbase         I6  calculation base per member and day (waprice, issue size, free-float, weight factor, cap,
                           weight, value, trades, volatility, alpha, beta, influence, R^2):
                           /analytics/{INDEX}/tickers/{T}?from&till (mandatory; page 20; ticker.cursor). IMOEX by default.
                           -> lake/index_calcbase/idx={INDEX}/member={T}/{Y}.parquet

Open periods: `plan <dataset> -o refresh=true` sends back to the queue the tasks whose period (month / year) contains
today or today-7 (so the last days of a just-closed period are picked up too). Such re-runs reuse the rows already in the
file and re-fetch only the last days; the stored rows of the re-fetched window that the new answer lacks are kept (a
re-run never shrinks a file: _keep_stored). index_weights also checks the PREV_DATE of the last stored snapshot (a
snapshot missing before it -> the whole month again). `-o full=true` (with replace_pending, or on a fresh plan) disables
the reuse and rebuilds the period from scratch.
Timestamps/dates are kept as ISS sends them (naive Moscow). Hive keys never repeat a column name of the file (idx=, member=).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import logging
import os
import zipfile
from collections import Counter
from pathlib import Path
from urllib.parse import quote

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..blocks import block_table, concat, cursor, rows
from ..http import AccessDenied, NotFound
from ..state import Task
from ..store import lake_file, write_parquet, write_raw_json
from .base import (Ctx, Dataset, IncompleteData, get_retry_empty, market_dates, month_days, months as month_range,
                   pages_cursor, register, today_msk)

log = logging.getLogger("moexdata.datasets.indices")

P = 1e9
AN = "/statistics/engines/stock/markets/index/analytics"
SESSIONS = {0: "morning", 1: "main", 2: "evening", 3: "total", 5: "weekend"}
SESSION_CODE = {v: str(k) for k, v in SESSIONS.items()}          # TRADINGSESSION is a string column in history
SESSION_RANK = {"total": 0, "main": 1, "weekend": 2, "evening": 3, "morning": 4}
# first archive month of each stock/index session (research/indices.md §3.2); used only when the archive list is empty
SESSION_START = {"total": (1995, 9), "main": (1995, 9), "evening": (2021, 3), "morning": (2021, 12), "weekend": (2025, 6)}
ARCHIVE_MARKETS = [("stock", "index"), ("state", "index")]
RECENT_DAYS = 45        # a closed month that ended less than this ago: its archive may still be forming -> per-day check
REF_PREFERRED = ("IMOEX", "RTSI", "IMOEX2", "RGBI", "GNDX")     # tie-break for the reference secid of an old archive

# Core set for daily composition snapshots (ASSET_UNIVERSE §9.3 "core-29" + MOEXINN: all 11 MOEX sector indices).
CORE = ["IMOEX", "IMOEX2", "MOEXBMI", "MOEX10", "MOEXBC", "RTSI", "RUBMI", "MCXSM",
        "MOEXOG", "MOEXFN", "MOEXMM", "MOEXEU", "MOEXCN", "MOEXCH", "MOEXTN", "MOEXIT", "MOEXRE", "MOEXINN", "MOEXTL",
        "RGBI", "RUABITR", "RUCBTRNS", "RUMBTRNS", "RUCBITR", "RUMBITR", "RUEYBCSTR", "RUCBHYTR", "RUFLCBTR",
        "EPSI", "BPSI"]


# ── small helpers ───────────────────────────────────────────────────────────────────────────────────────────────────
def _d(v) -> dt.date | None:
    if v is None or v == "":
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


def _ym(v) -> tuple[int, int]:
    s = str(v)
    return int(s[:4]), int(s[5:7])


def _month_end(y: int, m: int) -> dt.date:
    return dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)


def _last_weekday(y: int, m: int) -> dt.date:
    d = _month_end(y, m)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def _q(part: str) -> str:
    """Path component for ISS: index ids contain '+' (RUGBITR5+), sent as %2B."""
    return quote(str(part), safe="")


def _as_list(v, conv=None) -> list | None:
    """A plan option that may come from the CLI as a scalar (`-o years=2025`, `-o months=2026-08` is not JSON and stays
    a string) or as a list. None stays None (no filter)."""
    if v is None:
        return None
    out = list(v) if isinstance(v, (list, tuple, set)) else [v]
    return [conv(x) for x in out] if conv else out


def _calcbase_priority(phase: int, irank: int, trank: int, y: int) -> float:
    """Phase band, then index rank, member rank, newest year first. Offsets sized so that 288 indices x 1 828 members
    (RUABITR) still stay inside the phase band (< (phase + 1) * 1e9)."""
    return phase * P + 5e8 + irank * 1e6 + trank * 1e2 + min(max(2100 - y, 0), 99)


def _is_open(lo: dt.date, hi: dt.date, today: dt.date, lag_days: int = 7) -> bool:
    """The period [lo, hi] contains today or today-lag (a just-closed period still gets its last days)."""
    back = today - dt.timedelta(days=lag_days)
    return lo <= today <= hi or lo <= back <= hi


def _requeue_open(ctx: Ctx, name: str, tasks: list[Task], span, lag_days: int = 7) -> int:
    """Send back to pending the done/failed tasks of open periods (see _is_open). Month periods use a 7-day lag;
    year periods 40 days, so that a monthly refresh after the New Year holidays still closes December."""
    today = today_msk()
    keys = [t.key for t in tasks if _is_open(*span(t.p), today, lag_days)]
    n = ctx.state.requeue(name, keys) if keys else 0
    log.info("%s: refresh -> %d done/failed tasks of %d open ones sent back to pending", name, n, len(keys))
    return n


def _read_existing(path: Path) -> tuple[pa.Table | None, dict]:
    """The task's previous output (for re-runs of open periods) and its moexdata metadata. Read through a file object
    that is closed right away (Windows cannot replace a file that is still open; no hive-partition inference)."""
    if not path.exists():
        return None, {}
    try:
        with open(path, "rb") as f:
            t = pq.read_table(f)
        raw = (t.schema.metadata or {}).get(b"moexdata")
        return t.replace_schema_metadata(None), (json.loads(raw) if raw else {})
    except Exception as e:  # unreadable file -> refetch everything
        log.warning("cannot reuse %s: %r", path, e)
        return None, {}


def _before(t: pa.Table, col: str, cutoff: dt.date) -> pa.Table:
    return t.filter(pc.less(t[col], pa.scalar(cutoff, pa.date32())))


def _from(t: pa.Table, col: str, cutoff: dt.date) -> pa.Table:
    return t.filter(pc.greater_equal(t[col], pa.scalar(cutoff, pa.date32())))


def _keep_stored(ctx: Ctx, new: pa.Table, stored: pa.Table | None,
                 cols: list[str] | None = None) -> tuple[pa.Table, int]:
    """Re-run of an open period: the re-fetched rows `new` plus the rows the task had stored for the same window that
    `new` lacks -- per key `cols`, or per whole tradedate when cols is None (a composition snapshot is replaced as a
    whole). Rows the API returns win; a re-run never drops what it had: a transient empty or short answer (ISS_API §2.6)
    would otherwise erase stored days, for good when it is the last re-run of the period (the next re-run starts after
    the last stored date). Returns (table, stored rows kept); the count also goes to the task note."""
    if stored is None or not stored.num_rows:
        return new, 0
    if not new.num_rows or "tradedate" not in new.column_names:
        extra = stored
    elif cols is None:
        have = set(new.column("tradedate").to_pylist())
        extra = stored.filter(pa.array([d not in have for d in stored.column("tradedate").to_pylist()], pa.bool_()))
    else:
        cols = [c for c in cols if c in new.column_names and c in stored.column_names]
        have = set(_keys(new, cols))
        extra = stored.filter(pa.array([k not in have for k in _keys(stored, cols)], pa.bool_()))
    if not extra.num_rows:
        return new, 0
    days = sorted({str(d) for d in extra.column("tradedate").to_pylist()})
    ctx.extra.setdefault("notes", []).append(f"{extra.num_rows} stored rows kept (not in the re-fetched answer: "
                                             f"{', '.join(days[:5])}{' ...' if len(days) > 5 else ''})")
    return _cat(new, extra), extra.num_rows


def _max_date(t: pa.Table, col: str = "tradedate") -> dt.date | None:
    return pc.max(t[col]).as_py() if t.num_rows else None


def _keys(t: pa.Table, cols: list[str]) -> list[tuple]:
    return list(zip(*(t.column(c).to_pylist() for c in cols)))


def _dups(t: pa.Table, cols: list[str]) -> int:
    """Number of key values that occur more than once."""
    if not t.num_rows:
        return 0
    return sum(1 for v in Counter(_keys(t, cols)).values() if v > 1)


def _cat(*tables: pa.Table | None) -> pa.Table:
    return concat([t for t in tables if t is not None])


async def _analytics_list(ctx: Ctx) -> list[dict]:
    doc = await get_retry_empty(ctx, "iss", AN, {}, "indices")
    t = block_table(doc, "indices")
    if not t.num_rows:
        raise IncompleteData(f"{AN}: empty list of indices")
    return t.to_pylist()


def _select(ctx: Ctx, lst: list[dict], indices, default) -> list[dict]:
    """indices: None -> default; 'core' | 'rest' | 'all' | list of ids. Core ids first (CORE order), then list order."""
    sel = default if indices is None else indices
    by_id = {r["indexid"]: r for r in lst}
    if sel == "core":
        ids = [x for x in CORE if x in by_id]
    elif sel == "rest":
        ids = [r["indexid"] for r in lst if r["indexid"] not in CORE]
    elif sel == "all":
        ids = [x for x in CORE if x in by_id] + [r["indexid"] for r in lst if r["indexid"] not in CORE]
    else:
        wanted = [sel] if isinstance(sel, str) else list(sel)
        missing = [x for x in wanted if x not in by_id]
        if missing:
            ctx.extra.setdefault("plan_errors", []).append(f"indices without analytics: {missing}")
        ids = [x for x in wanted if x in by_id]
    return [by_id[x] for x in ids]


# ── I1: daily history of all indices ────────────────────────────────────────────────────────────────────────────────
def _archive_url(e: str, m: str, s: str, y: int, mo: int) -> str:
    sess = "" if s == "total" else f"/sessions/{s}"
    return f"/iss/downloads/engines/{e}/markets/{m}{sess}/years/{y:04d}/months/{mo:02d}/securities.json.zip"


def _api_path(e: str, m: str, s: str) -> str:
    if s == "total":
        return f"/history/engines/{e}/markets/{m}/securities"
    return f"/history/engines/{e}/markets/{m}/sessions/{s}/securities"


def _keycols(t: pa.Table) -> list[str]:
    return ["boardid", "secid", "tradedate"] + (["tradingsession"] if "tradingsession" in t.column_names else [])


async def _download(ctx: Ctx, file_url: str) -> bytes:
    """GET https://iss.moex.com{file_url} (a zip) through http.Client.download(): the iss client's rate limiter,
    connection pool, retries and stats. 200 text/html (subscriber-only archive) -> AccessDenied, 404 (no such
    archive: verified for a paused session month and a future month) -> NotFound, both permanent; a body that is not a
    zip is retried by the client (TransientError after its attempts -> the runner retries the task)."""
    ctx.requests += 1
    return await ctx.client("iss").download(file_url, magic=b"PK")


def _unzip_doc(content: bytes) -> dict:
    z = zipfile.ZipFile(io.BytesIO(content))
    names = [n for n in z.namelist() if not n.endswith("/")]
    if len(names) != 1:
        raise ValueError(f"zip members {names}")
    bad = z.testzip()
    if bad:
        raise zipfile.BadZipFile(f"CRC error in {bad}")
    return json.loads(z.read(names[0]))


def _save_raw(paths, file_url: str, content: bytes) -> Path:
    rel = file_url.split("/downloads/", 1)[-1].lstrip("/")
    path = paths.raw / "iss_archives" / Path(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_bytes(content)
    os.replace(tmp, path)
    return path


def _archive_table(doc: dict, e: str, s: str, y: int, mo: int) -> tuple[pa.Table, int, list[str]]:
    """(table without exact duplicate rows, rows removed, problems). Problems make the month go through the API."""
    b = doc.get("history")
    if not isinstance(b, dict) or not b.get("columns"):
        return pa.table({}), 0, ["no history block in the archive"]
    data = b.get("data") or []
    seen, uniq = set(), []
    for r in data:
        k = tuple(r)
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    t = block_table({"history": {**b, "data": uniq}}, "history")
    problems: list[str] = []
    if t.num_rows:
        lo, hi = dt.date(y, mo, 1), _month_end(y, mo)
        if "tradedate" not in t.column_names:
            return t, len(data) - len(uniq), ["no tradedate column"]
        out = sum(1 for d in t.column("tradedate").to_pylist() if d is None or d < lo or d > hi)
        if out:
            problems.append(f"{out} rows outside {y:04d}-{mo:02d}")
        if e == "stock" and "tradingsession" in t.column_names:
            codes = set(t.column("tradingsession").to_pylist())
            if codes != {SESSION_CODE[s]}:
                problems.append(f"tradingsession {sorted(map(str, codes))} in a '{s}' archive")
        n = _dups(t, _keycols(t))
        if n:
            problems.append(f"{n} conflicting duplicate keys")
    return t, len(data) - len(uniq), problems


def _merge(primary: pa.Table, extra: pa.Table, y: int, mo: int, code: str | None = None) -> pa.Table:
    """primary (API) rows + the valid extra (archive) rows whose key the primary does not have. Valid: unique key, date
    inside the month and, when `code` is given (stock), the task's TRADINGSESSION -- an archive flagged for foreign
    session codes must not leak rows of another session into this session's file."""
    if not extra.num_rows or "tradedate" not in extra.column_names:
        return primary
    lo, hi = dt.date(y, mo, 1), _month_end(y, mo)
    ek = _keys(extra, _keycols(extra))
    cnt = Counter(ek)
    have = set(_keys(primary, _keycols(primary))) if primary.num_rows else set()
    dates = extra.column("tradedate").to_pylist()
    if code is not None and "tradingsession" in extra.column_names:
        sess = [None if v is None else str(v) for v in extra.column("tradingsession").to_pylist()]
    else:
        sess = [code] * extra.num_rows
    mask = [k not in have and cnt[k] == 1 and d is not None and lo <= d <= hi and ss == code
            for k, d, ss in zip(ek, dates, sess)]
    return _cat(primary, extra.filter(pa.array(mask, pa.bool_())))


def _ref_secid(t: pa.Table) -> str | None:
    """Reference series of an archive: the secid with the most trade dates (ties: a well-known daily index, then name)."""
    if not t.num_rows:
        return None
    dates: dict = {}
    for s, d in zip(t.column("secid").to_pylist(), t.column("tradedate").to_pylist()):
        if s is not None and d is not None:
            dates.setdefault(s, set()).add(d)
    if not dates:
        return None
    rank = {x: i for i, x in enumerate(REF_PREFERRED)}
    return min(dates, key=lambda s: (-len(dates[s]), rank.get(s, len(rank)), str(s)))


async def _secid_dates(ctx: Ctx, e: str, m: str, s: str, secid: str, lo: dt.date, hi: dt.date) -> set[dt.date]:
    """Trade dates of one secid in [lo, hi] from the per-security history of the session (one request per month)."""
    path = f"{_api_path(e, m, s)}/{_q(secid)}"
    t = await pages_cursor(ctx, "iss", path, {"from": lo.isoformat(), "till": hi.isoformat()}, "history")
    if not t.num_columns:
        raise IncompleteData(f"{path} {lo}..{hi}: no history block")
    if not t.num_rows:
        return set()
    got = t.column("tradedate").to_pylist()
    if any(d is None or d < lo or d > hi for d in got):
        raise IncompleteData(f"{path}: rows outside {lo}..{hi} (from/till ignored?)")
    if {str(v).upper() for v in t.column("secid").to_pylist()} != {secid.upper()}:
        raise IncompleteData(f"{path}: rows of another secid")
    return set(got)


async def _api_days(ctx: Ctx, e: str, m: str, s: str, dates: list[dt.date]) -> pa.Table:
    """History of the whole market for each date (cursor-checked), validated: rows of that date and session only."""
    path = _api_path(e, m, s)
    tables = []
    for d in dates:
        t = await pages_cursor(ctx, "iss", path, {"date": d.isoformat()}, "history")
        if not t.num_columns:           # no history block at all (empty body): not the same as a day without rows
            raise IncompleteData(f"{path} date={d}: no history block")
        if not t.num_rows:
            continue
        bad = {x for x in t.column("tradedate").to_pylist() if x != d}
        if bad:
            raise IncompleteData(f"{path} date={d}: rows for other dates {sorted(map(str, bad))[:3]}")
        if e == "stock" and "tradingsession" in t.column_names and s in SESSION_CODE:
            codes = set(t.column("tradingsession").to_pylist())
            if codes != {SESSION_CODE[s]}:
                raise IncompleteData(f"{path} date={d}: tradingsession {sorted(map(str, codes))}")
        tables.append(t)
    return concat(tables)


async def _api_total(ctx: Ctx, e: str, m: str, s: str, d: dt.date) -> int:
    doc = await ctx.get("iss", _api_path(e, m, s), {"date": d.isoformat(), "limit": 1})
    c = cursor(doc, "history")
    if c is None:
        raise IncompleteData(f"{_api_path(e, m, s)} date={d}: no history.cursor")
    return int(c.get("TOTAL") or 0)


@register
class IndexDaily(Dataset):
    name = "index_daily"
    lane = "iss"
    description = "I1: daily history of all indices, all sessions (monthly archives; current month from the API)"

    async def plan(self, ctx: Ctx, sessions: list[str] | None = None, engines: list[str] | None = None,
                   months: list[str] | None = None, start: str | None = None, end: str | None = None,
                   refresh: bool = False, phase: int = 0, state_phase: int = 7, full: bool = False,
                   **_) -> list[Task]:
        """state/index (GNDX 2002-12..2012-03): its zips are subscriber-only (HTML), so its months come from the API by
        date (~31 requests each); every secid of it is also on stock/index with the full history -> long tail."""
        today = today_msk()
        sessions, engines, months = _as_list(sessions), _as_list(engines), _as_list(months)
        cur = (today.year, today.month)
        prev = (today.year - (today.month == 1), (today.month - 2) % 12 + 1)
        found: dict[tuple, dict] = {}
        for e, m in ARCHIVE_MARKETS:
            if engines and e not in engines:
                continue
            # A failed listing request (TransientError...) propagates: plan() fails loudly and is re-run, instead of
            # silently planning fewer sessions/months. Only a refused (HTML/404) or empty listing uses the fallback.
            try:
                files = rows(await ctx.get("iss", f"/archives/engines/{e}/markets/{m}/securities/monthly"), "files")
            except (AccessDenied, NotFound) as ex:
                files = []
                ctx.extra.setdefault("plan_errors", []).append(f"archive list {e}/{m}: {ex!r}")
            if not files:
                # no listing: every month of the market (stock: every session from its first archive month); run()
                # tries the deterministic URL, then the API by date
                lo_d, hi_d = await market_dates(ctx, e, m)
                hi_d = max(hi_d, today) if e == "stock" else hi_d
                starts = SESSION_START if e == "stock" else {"total": (lo_d.year, lo_d.month)}
                files = [{"year": y, "month": mo, "tradingsession": int(SESSION_CODE[s]) if e == "stock" else None}
                         for s, first in starts.items() for y, mo in month_range(lo_d, hi_d) if (y, mo) >= first]
                ctx.extra.setdefault("plan_errors", []).append(f"archive list {e}/{m} empty: {len(files)} "
                                                               f"session-months planned from {lo_d}..{hi_d}")
            for f in files:
                code = f.get("tradingsession")
                s = "total" if code is None else SESSIONS.get(int(code))
                if s is None:
                    ctx.extra.setdefault("plan_errors", []).append(f"{e}/{m}: unknown tradingsession {code} ({f})")
                    continue
                found[(e, m, s, int(f["year"]), int(f["month"]))] = f
            if e == "stock":
                # the current and the previous month for every session still published (the archive list may lag)
                recent = {k[2] for k in found if k[0] == e and (k[3], k[4]) >= prev}
                for s in recent:
                    for ym in (prev, cur):
                        found.setdefault((e, m, s, *ym), {})
        wanted = {_ym(x) for x in months} if months else None
        lo_ym, hi_ym = (_ym(start) if start else None), (_ym(end) if end else None)
        tasks = []
        for (e, m, s, y, mo), f in sorted(found.items()):
            if (sessions and s not in sessions) or (wanted and (y, mo) not in wanted) \
                    or (lo_ym and (y, mo) < lo_ym) or (hi_ym and (y, mo) > hi_ym):
                continue
            ph = phase if e == "stock" else state_phase
            pr = ph * P + 2e5 + SESSION_RANK.get(s, 9) * 1e4 + (2100 - y) * 13 + (12 - mo)
            tasks.append(self.task(f"{e}/{m}/{s}/{y:04d}-{mo:02d}", pr, engine=e, market=m, session=s, year=y,
                                   month=mo, file_url=f.get("file_url"), file_size=f.get("file_size"), full=full))
        if refresh:
            _requeue_open(ctx, self.name, tasks,
                          lambda p: (dt.date(p["year"], p["month"], 1), _month_end(p["year"], p["month"])))
        return tasks

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        e, m, s, y, mo = p["engine"], p["market"], p["session"], int(p["year"]), int(p["month"])
        path = lake_file(ctx.paths, self.name, f"engine={e}", f"market={m}", f"session={s}", f"year={y}",
                         name=f"{y:04d}-{mo:02d}")
        today = today_msk()
        if (y, mo) >= (today.year, today.month):
            table, meta = await self._current(ctx, p, path, today)
        else:
            table, meta = await self._closed(ctx, p)
        if not table.num_rows:
            return 0
        kc = _keycols(table)
        n = _dups(table, kc)
        if n:
            raise IncompleteData(f"{task.key}: {n} duplicate keys {kc}")
        table = table.sort_by([("tradedate", "ascending"), ("boardid", "ascending"), ("secid", "ascending")])
        write_parquet(path, table, {"dataset": self.name, "key": task.key, **meta})
        ctx.extra["note"] = meta.get("mode", "")
        return table.num_rows

    async def _current(self, ctx: Ctx, p: dict, path: Path, today: dt.date) -> tuple[pa.Table, dict]:
        """Open month: the API day by day; a re-run keeps the rows older than (last stored date - 2 days), re-fetches
        the rest and keeps the stored rows of that window the answer lacks (_keep_stored)."""
        e, m, s, y, mo = p["engine"], p["market"], p["session"], int(p["year"]), int(p["month"])
        lo, hi = dt.date(y, mo, 1), min(_month_end(y, mo), today)
        keep = stored = None
        old, meta = _read_existing(path)
        if old is not None and old.num_rows and meta.get("mode") == "api" and not p.get("full"):
            lo = max(lo, _max_date(old) - dt.timedelta(days=2))
            keep, stored = _before(old, "tradedate", lo), _from(old, "tradedate", lo)
        t = await _api_days(ctx, e, m, s, month_days(y, mo, lo, hi))
        t, kept = _keep_stored(ctx, t, stored, _keycols(old) if old is not None else None)
        return _cat(keep, t), {"mode": "api", "src": _api_path(e, m, s), "api_from": lo.isoformat(),
                               "api_till": hi.isoformat(), "reused_rows": keep.num_rows if keep is not None else 0,
                               "stored_rows_kept": kept}

    async def _closed(self, ctx: Ctx, p: dict) -> tuple[pa.Table, dict]:
        e, m, s, y, mo = p["engine"], p["market"], p["session"], int(p["year"]), int(p["month"])
        url = p.get("file_url") or _archive_url(e, m, s, y, mo)
        all_days = month_days(y, mo)
        try:
            content = await _download(ctx, url)
        except (NotFound, AccessDenied) as ex:
            t = await _api_days(ctx, e, m, s, all_days)
            return t, {"mode": "api", "src": _api_path(e, m, s), "archive": url,
                       "archive_error": f"{type(ex).__name__}: {ex}"}
        try:
            doc = _unzip_doc(content)
        except (zipfile.BadZipFile, ValueError, KeyError, UnicodeDecodeError) as ex:
            raise IncompleteData(f"{url}: unreadable archive ({ex!r})")
        raw = _save_raw(ctx.paths, url, content)
        arch, removed, problems = _archive_table(doc, e, s, y, mo)
        meta = {"mode": "archive", "src": url, "raw": raw.relative_to(ctx.paths.root).as_posix(),
                "zip_bytes": len(content), "listed_bytes": p.get("file_size"),
                "zip_sha256": hashlib.sha256(content).hexdigest(), "exact_duplicates_removed": removed}
        # Consistency with the API (cursor TOTAL at limit=1, one request per checked date). A month that ended less than
        # RECENT_DAYS ago may still have a forming archive (lagging, repeated rows): every calendar day is checked and
        # only the short days are re-fetched. An older archive is final: its last date, the last weekday and the last
        # calendar day of the month are checked, plus the trade dates of a reference secid (the archive's series with
        # the most dates) against its per-security history (1 request: a day missing in the middle of the month shows
        # up here); any shortfall -> the whole month from the API.
        recent = _month_end(y, mo) >= today_msk() - dt.timedelta(days=RECENT_DAYS)
        checks, short, reasons = {}, [], []
        if not problems:
            per_day = Counter(arch.column("tradedate").to_pylist()) if arch.num_rows else Counter()
            probe = all_days if recent else sorted({*(sorted(per_day)[-1:]), _last_weekday(y, mo), _month_end(y, mo)})
            for d in probe:
                api_n = await _api_total(ctx, e, m, s, d)
                checks[d.isoformat()] = [per_day.get(d, 0), api_n]
                if api_n > per_day.get(d, 0):
                    short.append(d)
                    reasons.append(f"{d}: archive {per_day.get(d, 0)} rows < API TOTAL {api_n}")
            ref = None if recent else _ref_secid(arch)
            if ref is not None:
                have = {d for sid, d in zip(arch.column("secid").to_pylist(), arch.column("tradedate").to_pylist())
                        if sid == ref}
                api_dates = await _secid_dates(ctx, e, m, s, ref, dt.date(y, mo, 1), _month_end(y, mo))
                missing = sorted(api_dates - have)
                meta["ref_check"] = {"secid": ref, "archive_dates": len(have), "api_dates": len(api_dates),
                                     "missing": [d.isoformat() for d in missing]}
                if missing:
                    short += [d for d in missing if d not in short]
                    reasons.append(f"{ref}: {len(missing)} API dates missing in the archive "
                                   f"{[d.isoformat() for d in missing[:5]]}")
        meta["api_check"] = checks          # date -> [archive rows, API TOTAL]
        meta["check"] = "every day" if recent else "probes"
        if problems or short:
            days_ = sorted(short) if (recent and not problems) else all_days
            api = await _api_days(ctx, e, m, s, days_)
            problems += reasons
            meta.update(mode="archive+api", problems=problems, api_src=_api_path(e, m, s), api_rows=api.num_rows,
                        api_days=len(days_))
            return _merge(api, arch, y, mo, SESSION_CODE[s] if e == "stock" else None), meta
        return arch, meta


# ── I5: list of indices with analytics, membership intervals ────────────────────────────────────────────────────────
@register
class IndexAnalytics(Dataset):
    name = "index_analytics"
    lane = "iss"
    description = "I5: indices with composition analytics (indexid, shortname, from, till); snapshot"

    async def plan(self, ctx: Ctx, refresh: bool = False, phase: int = 0, **_) -> list[Task]:
        tasks = [self.task("list", phase * P + 3e5)]
        if refresh:
            ctx.state.requeue(self.name, ["list"])
        return tasks

    async def run(self, ctx: Ctx, task: Task) -> int:
        doc = await get_retry_empty(ctx, "iss", AN, {}, "indices")
        t = block_table(doc, "indices")
        if not t.num_rows:
            raise IncompleteData(f"{AN}: empty list")
        ids = t.column("indexid").to_pylist()
        if len(set(ids)) != len(ids) or None in ids:
            raise IncompleteData(f"{AN}: duplicate/empty indexid")
        bad = [r["indexid"] for r in t.to_pylist() if r["from"] and r["till"] and r["from"] > r["till"]]
        if bad:
            raise IncompleteData(f"{AN}: from > till for {bad[:5]}")
        cols = await ctx.get("iss", f"{AN}/columns")
        day = today_msk().isoformat()
        write_raw_json(ctx.paths, "iss_index", f"analytics/{day}", {k: v for k, v in doc.items() if k[0] != "_"})
        write_raw_json(ctx.paths, "iss_index", f"analytics_columns/{day}",
                       {k: v for k, v in cols.items() if k[0] != "_"})
        return write_parquet(lake_file(ctx.paths, self.name, name="analytics"), t,
                             {"dataset": self.name, "key": task.key, "src": AN})


@register
class IndexTickers(Dataset):
    name = "index_tickers"
    lane = "iss"
    description = "I5: membership intervals per index (first/last date, no gaps); snapshot"

    async def plan(self, ctx: Ctx, indices=None, refresh: bool = False, phase: int = 0, **_) -> list[Task]:
        sel = _select(ctx, await _analytics_list(ctx), indices, "all")
        tasks = [self.task(r["indexid"], phase * P + 3e5 + 1 + i, indexid=r["indexid"]) for i, r in enumerate(sel)]
        if refresh:
            ctx.state.requeue(self.name, [t.key for t in tasks])
        return tasks

    async def run(self, ctx: Ctx, task: Task) -> int:
        x = task.p["indexid"]
        path = f"{AN}/{_q(x)}/tickers"
        t = block_table(await get_retry_empty(ctx, "iss", path, {}, "tickers"), "tickers")
        if not t.num_rows:
            raise IncompleteData(f"{path}: no tickers for an index listed with analytics")
        bad = sum(1 for a, b in zip(t.column("from").to_pylist(), t.column("till").to_pylist()) if a and b and a > b)
        if bad:
            raise IncompleteData(f"{path}: {bad} intervals with from > till")
        dup = _dups(t, [c for c in ("ticker", "tradingsession") if c in t.column_names])
        t = t.add_column(0, "indexid", pa.array([x] * t.num_rows, pa.string()))
        return write_parquet(lake_file(ctx.paths, self.name, f"idx={x}", name="tickers"), t,
                             {"dataset": self.name, "key": task.key, "src": path, "duplicate_tickers": dup})


# ── I5: composition snapshots ───────────────────────────────────────────────────────────────────────────────────────
async def _snapshot(ctx: Ctx, x: str, d: dt.date) -> tuple[pa.Table, dict]:
    """Composition of index x on date d (0 rows if d has no snapshot) and the analytics.cursor (PREV/NEXT_DATE)."""
    path = f"{AN}/{_q(x)}"
    tables, start, first, total = [], 0, None, 0
    while True:
        doc = await get_retry_empty(ctx, "iss", path, {"date": d.isoformat(), "limit": 500, "start": start},
                                    "analytics")
        c = cursor(doc, "analytics")
        if c is None:
            raise IncompleteData(f"{path} date={d}: no analytics.cursor")
        first = first or c
        total = int(c.get("TOTAL") or 0)
        t = block_table(doc, "analytics")
        if t.num_rows:
            tables.append(t)
        start += t.num_rows
        if t.num_rows == 0 or start >= total:
            break
    out = concat(tables)
    if out.num_rows < total:
        raise IncompleteData(f"{path} date={d}: {out.num_rows} rows < TOTAL {total}")
    if out.num_rows:
        dates = set(out.column("tradedate").to_pylist())
        if dates != {d}:
            raise IncompleteData(f"{path} date={d}: rows for {sorted(map(str, dates))[:3]}")
        ids = {str(v).upper() for v in out.column("indexid").to_pylist()}
        if ids != {x.upper()}:
            raise IncompleteData(f"{path} date={d}: indexid {sorted(ids)[:3]}")
        n = _dups(out, ["ticker", "tradingsession"])
        if n:
            raise IncompleteData(f"{path} date={d}: {n} duplicate tickers")
    return out, first


async def _walk(ctx: Ctx, x: str, d: dt.date, end: dt.date) -> tuple[list[pa.Table], dict]:
    """Snapshots of index x on date d and then along NEXT_DATE while <= end. Returns (tables, cursor of date d)."""
    tables, first = [], None
    while True:
        t, c = await _snapshot(ctx, x, d)
        first = c if first is None else first
        if t.num_rows:
            tables.append(t)
        nxt = _d(c.get("NEXT_DATE"))
        if nxt is None or nxt > end:
            return tables, first
        if nxt <= d:
            raise IncompleteData(f"{x}: NEXT_DATE {nxt} after {d} does not advance")
        d = nxt


def _sorted_snapshots(t: pa.Table) -> pa.Table:
    """Deterministic row order (a re-run that merges stored rows must write the same file as a fresh run)."""
    keys = [(c, "ascending") for c in ("tradedate", "tradingsession", "ticker") if c in t.column_names]
    return t.sort_by(keys) if t.num_rows and keys else t


def _weights_meta(table: pa.Table) -> dict:
    """Per-date weight sums (min/max) -- informative only: early RTSI weights are null, RUCBITR 2008 sums to ~78."""
    if not table.num_rows:
        return {}
    sums: dict = {}
    for d, w in zip(table.column("tradedate").to_pylist(), table.column("weight").to_pylist()):
        sums[d] = sums.get(d, 0.0) + (w or 0.0)
    return {"snapshots": len(sums), "weight_sum_min": round(min(sums.values()), 2),
            "weight_sum_max": round(max(sums.values()), 2)}


@register
class IndexWeights(Dataset):
    name = "index_weights"
    lane = "iss"
    description = "I5: daily composition snapshots with weights (core set), dates walked by NEXT_DATE"

    async def plan(self, ctx: Ctx, indices=None, start: str | None = None, end: str | None = None,
                   months: list[str] | None = None, refresh: bool = False, phase: int = 3, full: bool = False,
                   **_) -> list[Task]:
        today = today_msk()
        months = _as_list(months)
        wanted = {_ym(x) for x in months} if months else None
        tasks = []
        for rank, r in enumerate(_select(ctx, await _analytics_list(ctx), indices, "core")):
            x, lo, hi = r["indexid"], _d(r["from"]), min(_d(r["till"]) or today, today)
            if lo is None:
                continue
            lo2 = max(lo, _d(start)) if start else lo
            hi2 = min(hi, _d(end)) if end else hi
            for y, m in month_range(lo2, hi2):
                if wanted and (y, m) not in wanted:
                    continue
                pr = phase * P + 4e8 + rank * 1e4 + (2100 - y) * 13 + (12 - m)
                tasks.append(self.task(f"{x}/{y:04d}-{m:02d}", pr, indexid=x, year=y, month=m, lo=lo.isoformat(),
                                       full=full))
        if refresh:
            _requeue_open(ctx, self.name, tasks,
                          lambda p: (dt.date(p["year"], p["month"], 1), _month_end(p["year"], p["month"])))
        return tasks

    async def run(self, ctx: Ctx, task: Task) -> int:
        """Walk the month along NEXT_DATE. A re-run re-fetches the last stored snapshot and everything after it; the
        PREV_DATE of that snapshot must be a stored date (or before the month): otherwise a snapshot between the stored
        ones exists (published late, or lost by an earlier run) and the whole month is walked again. Stored snapshots
        the answer lacks are kept (_keep_stored, per date)."""
        p = task.p
        x, y, m = p["indexid"], int(p["year"]), int(p["month"])
        path = lake_file(ctx.paths, self.name, f"idx={x}", f"year={y}", name=f"{y:04d}-{m:02d}")
        first, end = dt.date(y, m, 1), _month_end(y, m)
        start = max(first, _d(p.get("lo")) or first)
        keep = stored = None
        gap = None
        old, _meta = _read_existing(path)
        if old is not None and old.num_rows and not p.get("full"):
            last = _max_date(old)
            tables, c0 = await _walk(ctx, x, max(start, last), end)
            prev = _d(c0.get("PREV_DATE"))
            if prev is not None and start <= prev < last and prev not in set(old.column("tradedate").to_pylist()):
                gap = prev.isoformat()
                ctx.extra.setdefault("notes", []).append(f"snapshot {gap} is not stored (before {last}): the whole "
                                                         f"month walked again")
                tables, _ = await _walk(ctx, x, start, end)
                stored = old
            else:
                keep, stored = _before(old, "tradedate", last), _from(old, "tradedate", last)
        else:
            tables, _ = await _walk(ctx, x, start, end)
        new, kept = _keep_stored(ctx, _cat(*tables), stored)
        table = _cat(keep, new)
        if not table.num_rows:
            return 0
        if _dups(table, ["tradedate", "ticker", "tradingsession"]):
            raise IncompleteData(f"{task.key}: duplicate (tradedate, ticker)")
        table = _sorted_snapshots(table)
        write_parquet(path, table, {"dataset": self.name, "key": task.key, "src": f"{AN}/{x}",
                                    "reused_rows": keep.num_rows if keep is not None else 0,
                                    "stored_rows_kept": kept, "missing_snapshot_found": gap, **_weights_meta(table)})
        return table.num_rows


@register
class IndexWeightsMonthly(Dataset):
    name = "index_weights_monthly"
    lane = "iss"
    description = "E3: first composition snapshot of every month (indices outside the core set)"

    async def plan(self, ctx: Ctx, indices=None, start: str | None = None, end: str | None = None,
                   years: list[int] | None = None, refresh: bool = False, phase: int = 7, full: bool = False,
                   **_) -> list[Task]:
        """E3 is phase 7 (long tail) in BACKFILL_PLAN §4; `-o phase=3` moves it next to I5."""
        today = today_msk()
        years = _as_list(years, int)
        tasks = []
        for rank, r in enumerate(_select(ctx, await _analytics_list(ctx), indices, "rest")):
            x, lo, hi = r["indexid"], _d(r["from"]), min(_d(r["till"]) or today, today)
            if lo is None:
                continue
            lo2 = max(lo, _d(start)) if start else lo
            hi2 = min(hi, _d(end)) if end else hi
            for y in range(hi2.year, lo2.year - 1, -1):
                if years and y not in years:
                    continue
                pr = phase * P + 4.5e8 + rank * 1e3 + (2100 - y)
                tasks.append(self.task(f"{x}/{y}", pr, indexid=x, year=y, lo=lo.isoformat(), full=full))
        if refresh:
            _requeue_open(ctx, self.name, tasks, lambda p: (dt.date(p["year"], 1, 1), dt.date(p["year"], 12, 31)),
                          lag_days=40)
        return tasks

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        x, y = p["indexid"], int(p["year"])
        path = lake_file(ctx.paths, self.name, f"idx={x}", name=str(y))
        lo = _d(p.get("lo")) or dt.date(y, 1, 1)
        today = today_msk()
        m0, keep, stored = 1, None, None
        old, _meta = _read_existing(path)
        if old is not None and old.num_rows and not p.get("full"):
            last = _max_date(old)                    # re-fetch the month of the last stored snapshot and later
            if last.year == y:
                m0 = last.month
                cut = dt.date(y, m0, 1)
                keep, stored = _before(old, "tradedate", cut), _from(old, "tradedate", cut)
        tables, known_next = [], None
        for mo in range(m0, 13):
            first, mend = dt.date(y, mo, 1), _month_end(y, mo)
            if first > today:
                break
            if mend < lo or (known_next is not None and known_next > mend):
                continue                             # before the index / the next snapshot is in a later month
            d = known_next if known_next is not None and known_next >= first else max(first, lo)
            t, c = await _snapshot(ctx, x, d)
            nxt = _d(c.get("NEXT_DATE"))
            if not t.num_rows and nxt is not None and nxt <= mend:
                t, c = await _snapshot(ctx, x, nxt)
                nxt = _d(c.get("NEXT_DATE"))
            if t.num_rows:
                tables.append(t)
            if nxt is None:
                break                                # no snapshot after this one
            known_next = nxt
        new, kept = _keep_stored(ctx, _cat(*tables), stored)
        table = _cat(keep, new)
        if not table.num_rows:
            return 0
        if _dups(table, ["tradedate", "ticker", "tradingsession"]):
            raise IncompleteData(f"{task.key}: duplicate (tradedate, ticker)")
        table = _sorted_snapshots(table)
        write_parquet(path, table, {"dataset": self.name, "key": task.key, "src": f"{AN}/{x}",
                                    "reused_rows": keep.num_rows if keep is not None else 0,
                                    "stored_rows_kept": kept, **_weights_meta(table)})
        return table.num_rows


# ── I6: calculation base per member ─────────────────────────────────────────────────────────────────────────────────
@register
class IndexCalcbase(Dataset):
    name = "index_calcbase"
    lane = "iss"
    description = "I6: index calculation base per member and day (free-float, weight factor, cap, beta...)"

    async def plan(self, ctx: Ctx, indices=None, tickers: list[str] | None = None, start: str | None = None,
                   end: str | None = None, years: list[int] | None = None, refresh: bool = False, phase: int = 3,
                   full: bool = False, **_) -> list[Task]:
        today = today_msk()
        tickers, years = _as_list(tickers), _as_list(years, int)
        tasks = []
        for irank, r in enumerate(_select(ctx, await _analytics_list(ctx), indices, ["IMOEX"])):
            x = r["indexid"]
            doc = await get_retry_empty(ctx, "iss", f"{AN}/{_q(x)}/tickers", {}, "tickers")
            members = block_table(doc, "tickers").to_pylist()
            if not members:
                ctx.extra.setdefault("plan_errors", []).append(f"{x}: no tickers")
                continue
            # order: current members by weight (latest snapshot), then former members by last membership date
            snap = block_table(await ctx.get("iss", f"{AN}/{_q(x)}", {"limit": 500}), "analytics")
            weight = {row["ticker"]: row["weight"] or 0.0 for row in snap.to_pylist()} if snap.num_rows else {}
            members.sort(key=lambda mm: (0 if mm["ticker"] in weight else 1, -weight.get(mm["ticker"], 0.0),
                                         -((_d(mm["till"]) or today).toordinal()), mm["ticker"]))
            for trank, mm in enumerate(members):
                t, lo, hi = mm["ticker"], _d(mm["from"]), min(_d(mm["till"]) or today, today)
                if not t or lo is None or (tickers and t not in tickers):
                    continue
                lo2 = max(lo, _d(start)) if start else lo
                hi2 = min(hi, _d(end)) if end else hi
                for y in range(hi2.year, lo2.year - 1, -1):
                    if years and y not in years:
                        continue
                    tasks.append(self.task(f"{x}/{t}/{y}", _calcbase_priority(phase, irank, trank, y), indexid=x,
                                           ticker=t, year=y, full=full))
        if refresh:
            _requeue_open(ctx, self.name, tasks, lambda p: (dt.date(p["year"], 1, 1), dt.date(p["year"], 12, 31)),
                          lag_days=40)
        return tasks

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        x, t_, y = p["indexid"], p["ticker"], int(p["year"])
        path = lake_file(ctx.paths, self.name, f"idx={x}", f"member={t_}", name=str(y))
        lo, hi = dt.date(y, 1, 1), dt.date(y, 12, 31)
        keep = stored = None
        old, _meta = _read_existing(path)
        if old is not None and old.num_rows and not p.get("full"):
            lo = max(lo, _max_date(old) - dt.timedelta(days=3))
            keep, stored = _before(old, "tradedate", lo), _from(old, "tradedate", lo)
        src = f"{AN}/{_q(x)}/tickers/{_q(t_)}"
        t = await pages_cursor(ctx, "iss", src, {"from": lo.isoformat(), "till": hi.isoformat()}, "ticker")
        if not t.num_columns:           # no ticker block at all (empty body): retry, never record "no data"
            raise IncompleteData(f"{src} {lo}..{hi}: no ticker block")
        if t.num_rows:
            out = sum(1 for d in t.column("tradedate").to_pylist() if d is None or d < lo or d > hi)
            if out:
                raise IncompleteData(f"{src}: {out} rows outside {lo}..{hi}")
            if {str(v).upper() for v in t.column("indexid").to_pylist()} != {x.upper()}:
                raise IncompleteData(f"{src}: rows of another index")
            if {str(v).upper() for v in t.column("ticker").to_pylist()} != {t_.upper()}:
                raise IncompleteData(f"{src}: rows of another ticker")
        t, kept = _keep_stored(ctx, t, stored, ["tradedate", "tradingsession"])
        table = _cat(keep, t)
        if not table.num_rows:
            return 0
        if _dups(table, ["tradedate", "tradingsession"]):
            raise IncompleteData(f"{task.key}: duplicate tradedate")
        table = table.sort_by([(c, "ascending") for c in ("tradedate", "tradingsession") if c in table.column_names])
        write_parquet(path, table, {"dataset": self.name, "key": task.key, "src": src,
                                    "reused_rows": keep.num_rows if keep is not None else 0, "stored_rows_kept": kept})
        return table.num_rows
