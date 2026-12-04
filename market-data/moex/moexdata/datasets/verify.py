"""Quality checks of the lake (no HTTP): dataset 'verify', lane 'ticks'. Also registers 'bars_from_ticks' (derived.py).

Checks (BACKFILL_PLAN §7, ISS_API §7 / §9.3):
  ticks_vs_history    for a tick market and month: trades per trading-session date and board in the tick files
                      (lake/ticks) = sum(NUMTRADES) of the daily history (lake/history, session total) of that date.
                      Session date = TRADE_SESSION_DATE of the trade (shares: weekend trades belong to Monday, whose
                      history total includes them), FORTS/options: the tick file date (= trading session), FX: date.
  candles_vs_history  for a candle interval, market and year: sum(candle volume) per security and session date =
                      history VOLUME of the same board (board path) or of the best-matching main board (board-less
                      share path, which stitches boards over time). Weekend candles belong to the next history date,
                      FORTS evening candles (>= 19:00 before 2026-03-23) to the next trading date. Plus stale-split
                      detection: a share candle file fetched before a split of that share that happened after its
                      first bar -- ISS rewrote those candles, the file must be re-fetched.

Statuses: ok | warn (tiny mismatch or known ISS quirk, no action) | fail (mismatch beyond tolerance) |
          missing (history has trades, no tick file / no candles that day) | truncated (FX tick day cut at 5000 trades
          before ~2018-12, unrecoverable) | known_gap (shares 2003-01..05 ticks do not exist) | no_reference (the
          history needed for the comparison is not in the lake yet) | extra (ticks/candles on a day history lacks) |
          stale_split.
Tolerances (BACKFILL_PLAN §7): ticks exact from 2010-01-01, 0.05 % before (shares 2005-06-01: -10 of 35 886);
          |diff| <= max(2, 0.05 %) is 'warn' at any date (options 2012-03-01: +2 of 11 450); repo/ccp/gcc 3 %
          (repo 2026-09-23: 631 of 646); FORTS: exact = ok, <= 1 % = warn (not calibrated yet, ISS_API §9.3).
          Candles 0.1 %, 0.3 % up to 2013 (SBER 2013-06-03: -0.24 %); FORTS candles are 1-7 % (up to 40 % on roll
          days) below history (off-book trades) -> ok when 0.5 <= candles/history <= 1.001, else warn; FORTS daily
          candles (interval 24) are skipped (ISS_API §9.2).
Candle dates -> history dates: a candle belongs to the first trading date of the market (any history row of the market
that month) on or after its calendar date (weekend sessions -> Monday; FORTS evening >= 19:00 before 2026-03-23 ->
next date); months whose history file is not in the lake yet give one no_reference row per security and month.
Rows with status fail/missing/stale_split/extra carry requeue_dataset + requeue_keys: the task keys whose re-run should
fix them (ticks '{market}/{date}', history '{engine}/{market}/{YYYY-MM}', candles '{e}/{m}/{board}/{secid}/{iv}/{y}').
`python -m moexdata.catalog requeue [--apply]` lists / applies them.

Output: lake/quality/check_name={ticks_vs_history|candles_vs_history}/market={engine}.{market}/year={Y}/{name}.parquet
        name = YYYY-MM (ticks) or i{interval} (candles). Rows: one per (date, board[, secid]) + 'ALL' day rows (ticks).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

import duckdb
import pyarrow as pa

from .. import derived
from ..state import Task
from ..store import write_parquet
from .base import Ctx, Dataset, register, today_msk

log = logging.getLogger("moexdata.verify")

derived.make_dataset()          # registers 'bars_from_ticks' (derived.py is not inside datasets/)

TICK_MARKETS = {  # tick market -> (history engine, history market)
    "shares": ("stock", "shares"), "bonds": ("stock", "bonds"), "selt": ("currency", "selt"),
    "forts": ("futures", "forts"), "options": ("futures", "options"), "repo": ("stock", "repo"),
    "ccp": ("stock", "ccp"), "gcc": ("stock", "gcc"),
}
TICKS_FROM = {"shares": dt.date(2000, 1, 5), "bonds": dt.date(2000, 6, 1), "selt": dt.date(2000, 1, 5),
              "forts": dt.date(2014, 1, 9), "options": dt.date(2011, 1, 11), "repo": dt.date(2011, 3, 1),
              "ccp": dt.date(2013, 2, 1), "gcc": dt.date(2016, 2, 1)}
KNOWN_GAPS = {"shares": [(dt.date(2003, 1, 1), dt.date(2003, 5, 31))]}
WEEKEND_SESSIONS_FROM = {"shares": dt.date(2025, 3, 1), "bonds": dt.date(2000, 6, 1)}
EXACT_FROM = dt.date(2010, 1, 1)
TOL_OLD = 0.0005
# market -> (ok tolerance, warn tolerance) for ticks vs NUMTRADES; default: exact (0.05 % before 2010), warn 0.05 %
TOL_TICKS = {"repo": (0.03, 0.03), "ccp": (0.03, 0.03), "gcc": (0.03, 0.03), "forts": (0.0, 0.01)}
TOL_CANDLES = 0.001
TOL_CANDLES_OLD = 0.003            # candle years <= 2013
CANDLE_MAP_DAYS = 10               # a candle maps to a trading date at most this many days later
T0_T_PLUS_OVERLAP = (dt.date(2013, 3, 25), dt.date(2013, 8, 30))   # T+ candles contain T0 trades (ISS_API §9.2)
FORTS_NEW_TRADEDATE = dt.date(2026, 3, 23)                        # ISS_API §6.3
# boards never used as the reference of a board-less candle series (ASSET_UNIVERSE §2.2, §3.2)
NON_MAIN_BOARDS = {"SMAL", "SPEQ", "EQDP", "TQDP", "EQCC", "TQDB", "TQDU", "SPOB", "AUCT", "PACT", "PAYT", "AUBB",
                   "LICU", "FIXS", "FIXN", "PSEQ", "PTEQ", "PSOB", "PTOB", "PSAU"}
CANDLE_SKIP = {("stock", "index"), ("currency", "index"), ("currency", "selt"), ("currency", "otcindices"),
               ("state", "index")}   # index volume is 0, FX candles have no volume
FAIL_STATUSES = ("fail", "missing", "stale_split", "extra")

SCHEMA = pa.schema([
    ("date", pa.date32()), ("secid", pa.string()), ("boardid", pa.string()), ("interval", pa.int64()),
    ("expected", pa.float64()), ("actual", pa.float64()), ("diff", pa.float64()), ("rel_diff", pa.float64()),
    ("tolerance", pa.float64()), ("status", pa.string()), ("detail", pa.string()), ("task_status", pa.string()),
    ("requeue_dataset", pa.string()), ("requeue_keys", pa.list_(pa.string())), ("checked_at", pa.timestamp("ms")),
])


def quality_path(lake: Path, check: str, engine: str, market: str, year: int, name: str) -> Path:
    return lake / "quality" / f"check_name={check}" / f"market={engine}.{market}" / f"year={year}" / f"{name}.parquet"


def _sql_list(paths: list[Path]) -> str:
    return "[" + ", ".join("'" + p.as_posix().replace("'", "''") + "'" for p in paths) + "]"


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def _month_bounds(y: int, m: int) -> tuple[dt.date, dt.date]:
    first = dt.date(y, m, 1)
    last = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
    return first, last


def _rel(diff: float, expected: float) -> float | None:
    return None if not expected else diff / expected


# ── state lookup (optional; read-only) ─────────────────────────────────────────────────────────────────────────────
def task_statuses(db: sqlite3.Connection | None, dataset: str, keys: list[str]) -> dict[str, str]:
    if db is None or not keys:
        return {}
    out = {}
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        q = f"SELECT key, status FROM tasks WHERE dataset=? AND key IN ({','.join('?' * len(chunk))})"
        out.update(dict(db.execute(q, [dataset, *chunk]).fetchall()))
    return out


def open_state_ro(root_state: Path) -> sqlite3.Connection | None:
    f = root_state / "tasks.sqlite"
    if not f.exists():
        return None
    try:
        return sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True, timeout=30)
    except sqlite3.Error:
        return None


# ── ticks vs history ────────────────────────────────────────────────────────────────────────────────────────────────
def tick_inputs(lake: Path, market: str, y: int, m: int) -> tuple[list[Path], Path]:
    """Tick files of the month plus the 7 days before (weekend trades of the first Monday), history month file."""
    first, last = _month_bounds(y, m)
    lo = first - dt.timedelta(days=7)
    files = []
    for yy in sorted({lo.year, y}):
        ydir = lake / "ticks" / f"market={market}" / f"year={yy}"
        if not ydir.exists():
            continue
        for f in os.scandir(ydir):
            if f.name.endswith(".parquet"):
                try:
                    d = dt.date.fromisoformat(f.name[:-8])
                except ValueError:
                    continue
                if lo <= d <= last:
                    files.append(Path(f.path))
    e, hm = TICK_MARKETS[market]
    hist = lake / "history" / f"engine={e}" / f"market={hm}" / f"year={y}" / f"{y:04d}-{m:02d}.parquet"
    return sorted(files), hist


def _tick_keys_for(market: str, sd: dt.date, contributing: set[dt.date]) -> list[str]:
    days = set(contributing) | {sd}
    wk = WEEKEND_SESSIONS_FROM.get(market)
    if wk and sd >= wk and sd.weekday() == 0:          # Monday: its history total includes Sat/Sun sessions
        days |= {sd - dt.timedelta(days=2), sd - dt.timedelta(days=1)}
    return [f"{market}/{d.isoformat()}" for d in sorted(days)]


def check_ticks_month(lake: Path, market: str, y: int, m: int, statuses: dict[str, str] | None = None) -> pa.Table:
    """Rows of the ticks_vs_history check for one tick market and month (synchronous, DuckDB)."""
    statuses = statuses or {}
    first, last = _month_bounds(y, m)
    files, hist = tick_inputs(lake, market, y, m)
    e, hm = TICK_MARKETS[market]
    hist_key = f"{e}/{hm}/{y:04d}-{m:02d}"
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    con = duckdb.connect()
    try:
        con.execute("SET threads=2")
        # --- actual: ticks per (session date, board), and which file dates feed each session date
        actual: dict[tuple, float] = defaultdict(float)
        feeders: dict[dt.date, set] = defaultdict(set)
        truncated: set[dt.date] = set()
        if files:
            src = _sql_list(files)
            cols = {r[0].lower() for r in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet({src}, union_by_name=true, hive_partitioning=false)").fetchall()}
            fdate = "CAST(regexp_extract(filename, '(\\d{4}-\\d{2}-\\d{2})\\.parquet$', 1) AS DATE)"
            sd = fdate if (market in derived.SESSION_FILE_MARKETS or "trade_session_date" not in cols) \
                else f"coalesce(trade_session_date, {fdate})"
            tn = "tradeno" if "tradeno" in cols else "NULL::BIGINT"
            # for FORTS (not options: their NUMTRADES includes off-market deals), count only on-market trades (exclude offmarketdeal=1) for NUMTRADES comparison
            if "offmarketdeal" in cols and market == "forts":
                count_expr = "count(*) FILTER (WHERE coalesce(offmarketdeal, 0) = 0) AS n"
            else:
                count_expr = "count(*) AS n"
            rows = con.execute(
                f"SELECT {sd} AS sd, {fdate} AS fd, boardid, {count_expr}, max({tn}) AS max_tn "
                f"FROM read_parquet({src}, union_by_name=true, hive_partitioning=false, filename=true) "
                f"GROUP BY ALL").fetchall()
            per_file: dict[dt.date, list] = defaultdict(lambda: [0, 0])
            for sdv, fd, board, n, max_tn in rows:
                if first <= sdv <= last:
                    actual[(sdv, board)] += n
                    feeders[sdv].add(fd)
                per_file[fd][0] += n
                per_file[fd][1] = max(per_file[fd][1], max_tn or 0)
            # FX before ~2018-12: exactly 5000 trades and every TRADENO = 0 (or flagged by the ticks task)
            from ..store import read_meta
            for f in files:
                fd = dt.date.fromisoformat(f.name[:-8])
                n, mx = per_file.get(fd, (0, 0))
                if (n == 5000 and mx == 0) or read_meta(f).get("truncated"):
                    truncated.add(fd)
        # --- expected: history NUMTRADES per (date, board)
        expected: dict[tuple, float] = defaultdict(float)
        have_hist = hist.exists()
        if have_hist:
            hcols = {r[0].lower() for r in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{hist.as_posix()}', hive_partitioning=false)").fetchall()}
            if "numtrades" in hcols:
                for d, board, n in con.execute(
                        f"SELECT tradedate, boardid, sum(numtrades) FROM read_parquet('{hist.as_posix()}', "
                        f"hive_partitioning=false) WHERE tradedate BETWEEN ? AND ? GROUP BY ALL",
                        [first, last]).fetchall():
                    if n:
                        expected[(d, board)] += float(n)
            else:
                have_hist = False
    finally:
        con.close()

    days = sorted({k[0] for k in actual} | {k[0] for k in expected})
    out = []

    def row(d, board, exp, act, tol, status, detail="", rq_ds=None, rq_keys=None):
        diff = None if exp is None or act is None else act - exp
        out.append({"date": d, "secid": None, "boardid": board, "interval": None, "expected": exp, "actual": act,
                    "diff": diff, "rel_diff": _rel(diff, exp) if diff is not None else None, "tolerance": tol,
                    "status": status, "detail": detail,
                    "task_status": statuses.get(f"{market}/{d.isoformat()}"),
                    "requeue_dataset": rq_ds, "requeue_keys": rq_keys, "checked_at": now})

    def tols(d) -> tuple[float, float]:
        return TOL_TICKS.get(market, (0.0 if d >= EXACT_FROM else TOL_OLD, TOL_OLD))

    def grade(d, exp, act, budget: float = 0.0) -> tuple[str, float]:
        """budget: absolute warn allowance of the whole day (board rows share the day's tolerance)."""
        tol, warn_tol = tols(d)
        diff = abs(act - exp)
        if diff <= exp * tol + 1e-9:
            return "ok", tol
        if diff <= max(2.0, exp * warn_tol, budget):
            return "warn", tol
        return "fail", tol

    # max expected date in this month (if any history data exists)
    max_expected_date = max([d for d in expected.keys()], default=None)[0] if expected else None

    for d in days:
        exp = sum(v for (dd, _), v in expected.items() if dd == d)
        act = sum(v for (dd, _), v in actual.items() if dd == d)
        in_gap = any(a <= d <= b for a, b in KNOWN_GAPS.get(market, []))
        trunc = bool(feeders.get(d, set()) & truncated) or (d in truncated)
        tick_keys = _tick_keys_for(market, d, feeders.get(d, set()))
        if not have_hist:
            row(d, "ALL", None, act, None, "no_reference", "history month not in the lake")
            continue
        if exp == 0 and act > 0:
            # weekend trades (Sat/Sun) have TRADE_SESSION_DATE=Monday, but Monday's history might not be published yet
            # if date is beyond what we have history for, treat as no_reference (pending) rather than extra
            if d > (max_expected_date or last) or d >= today_msk():
                row(d, "ALL", None, act, None, "no_reference", "history for this date not yet in the lake")
            else:
                row(d, "ALL", 0.0, act, None, "extra", "ticks on a date without history trades", "history", [hist_key])
            continue
        if act == 0:
            if in_gap:
                row(d, "ALL", exp, 0.0, None, "known_gap", "no tick history exists for this period")
            elif d < TICKS_FROM.get(market, dt.date.min):
                row(d, "ALL", exp, 0.0, None, "known_gap", "before the first tick date of the market")
            else:
                row(d, "ALL", exp, 0.0, None, "missing", "history has trades, no tick file", "ticks", tick_keys)
            continue
        if trunc:
            row(d, "ALL", exp, act, None, "truncated", "FX day cut at the first 5000 trades (TRADENO=0)")
        else:
            st, tol = grade(d, exp, act)
            if st == "fail":
                if act < exp:
                    row(d, "ALL", exp, act, tol, st, "fewer ticks than NUMTRADES", "ticks", tick_keys)
                else:
                    row(d, "ALL", exp, act, tol, st, "more ticks than NUMTRADES", "history", [hist_key])
            else:
                row(d, "ALL", exp, act, tol, st)
        # board rows: diagnostics only (the day row carries the requeue keys); they share the day's warn budget
        budget = max(2.0, exp * tols(d)[1])
        for board in sorted({b for (dd, b) in expected if dd == d} | {b for (dd, b) in actual if dd == d},
                            key=lambda b: b or ""):
            be, ba = expected.get((d, board), 0.0), actual.get((d, board), 0.0)
            if trunc:
                bst, btol = "truncated", None
            elif be == 0:
                bst, btol = ("warn" if ba <= budget else "extra"), None
            else:
                bst, btol = grade(d, be, ba, budget)
            row(d, board, be, ba, btol, bst, "board")
    return pa.Table.from_pylist(out, schema=SCHEMA)


# ── candles vs history ──────────────────────────────────────────────────────────────────────────────────────────────
def candle_files(lake: Path, iv: int, engine: str, market: str, y: int) -> list[Path]:
    base = lake / "candles" / f"interval={iv}" / f"engine={engine}" / f"market={market}"
    out = []
    if not base.exists():
        return out
    for bdir in os.scandir(base):
        if not bdir.is_dir():
            continue
        for sdir in os.scandir(bdir.path):
            f = Path(sdir.path) / f"{y}.parquet"
            if sdir.is_dir() and f.exists():
                out.append(f)
    return out


_SPLITS_CACHE: dict[str, tuple[float, list[Path]]] = {}


def splits_file_candidates(lake: Path) -> list[Path]:
    """Parquet files of the ISS splits table (lake/refdata/splits/...), cached for 60 s (called per candle unit)."""
    from ..catalog import find_role_files
    key = str(lake)
    hit = _SPLITS_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    files = find_role_files(lake, "splits")
    _SPLITS_CACHE[key] = (time.monotonic(), files)
    return files


def check_candles_year(lake: Path, iv: int, engine: str, market: str, y: int) -> pa.Table:
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    files = candle_files(lake, iv, engine, market, y)
    empty = pa.Table.from_pylist([], schema=SCHEMA)
    if not files or (engine, market) in CANDLE_SKIP or iv not in (1, 10, 60, 24) or \
            (engine == "futures" and iv == 24):
        return empty
    hist_files = []
    for yy in (y, y + 1):
        hdir = lake / "history" / f"engine={engine}" / f"market={market}" / f"year={yy}"
        if hdir.exists():
            hist_files += [Path(f.path) for f in os.scandir(hdir) if f.name.endswith(".parquet")
                           and (yy == y or f.name.endswith("-01.parquet"))]
    months_present = set()
    for f in hist_files:
        try:
            months_present.add((int(f.name[:4]), int(f.name[5:7])))
        except ValueError:
            pass
    rows_out = []
    con = duckdb.connect()
    try:
        con.execute("SET threads=2")
        src = _sql_list(files)
        con.execute(
            f"CREATE TEMP TABLE c AS SELECT board, secid, begin, volume FROM read_parquet({src}, hive_partitioning=1, "
            f"union_by_name=1, hive_types_autocast=0)")
        if engine == "futures":
            cd = (f"CASE WHEN begin < TIMESTAMP '{FORTS_NEW_TRADEDATE} 00:00:00' AND hour(begin) >= 19 "
                  f"THEN CAST(begin AS DATE) + 1 ELSE CAST(begin AS DATE) END")
        else:
            cd = "CAST(begin AS DATE)"
        con.execute(f"CREATE TEMP TABLE cd AS SELECT board, secid, {cd} AS cdate, sum(volume) AS vol, count(*) AS bars "
                    f"FROM c GROUP BY ALL")
        span = {(b, s): (lo, hi) for b, s, lo, hi in con.execute(
            "SELECT board, secid, min(cdate), max(cdate) FROM cd GROUP BY ALL").fetchall()}
        stale_rows = _stale_split_rows(con, lake, files, engine, market, iv, y, now)
        hcols = set()
        hsrc = _sql_list(hist_files) if hist_files else ""
        if hist_files:
            hcols = {r[0].lower() for r in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet({hsrc}, union_by_name=true, hive_partitioning=false)").fetchall()}
        if not hist_files or "volume" not in hcols:
            for (b, s), (lo, hi) in span.items():
                rows_out.append(_crow(None, s, b, iv, None, None, None, "no_reference", "history year not in the lake",
                                      None, None, now))
            return pa.Table.from_pylist(rows_out + stale_rows, schema=SCHEMA)
        con.execute(f"CREATE TEMP TABLE h AS SELECT secid, boardid, tradedate, sum(volume) AS volume "
                    f"FROM read_parquet({hsrc}, union_by_name=true, hive_partitioning=false) GROUP BY ALL")
        # trading dates of the market (any row of any security): a candle date maps to the first one on/after it
        con.execute("CREATE TEMP TABLE md AS SELECT DISTINCT tradedate FROM h WHERE tradedate IS NOT NULL")
        con.execute(f"CREATE TEMP TABLE cs AS SELECT cd.board, cd.secid, cd.cdate, "
                    f"CASE WHEN md.tradedate - cd.cdate <= {CANDLE_MAP_DAYS} THEN md.tradedate END AS sd, "
                    f"cd.vol, cd.bars FROM cd ASOF LEFT JOIN md ON cd.cdate <= md.tradedate")
        cs = con.execute("SELECT board, secid, cdate, sd, vol, bars FROM cs").fetchall()
        hist: dict[str, dict[dt.date, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
        secids = {s for _, s in span}
        for s, b, d, v in con.execute("SELECT secid, boardid, tradedate, volume FROM h").fetchall():
            if s in secids:
                hist[s][d][b] = float(v or 0)
    finally:
        con.close()

    tol = TOL_CANDLES_OLD if y <= 2013 else TOL_CANDLES
    per_day: dict[tuple, list] = defaultdict(lambda: [0.0, 0])          # (board, secid, sd) -> [vol, bars]
    no_ref: dict[tuple, float] = defaultdict(float)                      # (board, secid, month start) -> vol
    for board, secid, cdate, sd, vol, bars in cs:
        if sd is None or (sd.year, sd.month) not in months_present or (cdate.year, cdate.month) not in months_present:
            no_ref[(board, secid, cdate.replace(day=1))] += float(vol or 0)
            continue
        acc = per_day[(board, secid, sd)]
        acc[0] += float(vol or 0)
        acc[1] += bars
    for (board, secid, m0), vol in sorted(no_ref.items()):
        rows_out.append(_crow(m0, secid, board, iv, None, vol, None, "no_reference",
                              "history month not in the lake (row = whole month)", None, None, now))
    have = set()
    for (board, secid, sd), (vol, bars) in sorted(per_day.items()):
        key = f"{engine}/{market}/{board}/{secid}/{iv}/{y}"
        have.add((board, secid, sd))
        hb = hist.get(secid, {}).get(sd, {})
        if board != "ALL":
            ref_board, exp = board, hb.get(board)
        else:
            cands = {b: v for b, v in hb.items() if b not in NON_MAIN_BOARDS}
            if cands:
                ref_board = min(cands, key=lambda b: abs(cands[b] - vol))
                exp = cands[ref_board]
            else:
                ref_board, exp = None, None
        if exp is None:
            rows_out.append(_crow(sd, secid, board, iv, None, vol, None, "extra",
                                  "candles on a trading date without a history row of the security", "history",
                                  [f"{engine}/{market}/{sd:%Y-%m}"], now))
            continue
        if engine == "futures":
            ratio = vol / exp if exp else None
            st = "ok" if (exp == 0 and vol == 0) or (ratio is not None and 0.5 <= ratio <= 1.001) else "warn"
            rows_out.append(_crow(sd, secid, board, iv, exp, vol, None, st, f"history board {ref_board}; "
                                  "FORTS history includes off-book trades", None, None, now))
            continue
        # handle exp=0 case specially (candles without history volume for this day)
        if exp == 0:
            rows_out.append(_crow(sd, secid, board, iv, 0.0, vol, None, "extra",
                                  "candles on a trading date without history volume", "history",
                                  [f"{engine}/{market}/{sd:%Y-%m}"], now))
            continue
        # for years <= 2015, use ratio-based tolerance (0.9 <= ratio <= 1.001 -> warn, no requeue)
        if y <= 2015:
            ratio = vol / exp if exp else None
            if ratio is not None and 0.9 <= ratio <= 1.001:
                st, rq = "warn", None
            elif ratio is not None and (ratio < 0.5 or ratio > 1.001):
                st, rq = "warn", None  # warn but no requeue, unless suspicion of data loss
            else:
                st, rq = "fail", [key]
            rows_out.append(_crow(sd, secid, board, iv, exp, vol, tol, st, f"history board {ref_board}",
                                  "candles" if rq else None, rq, now))
            continue
        # for years >= 2016, use tolerance-based check (0.1%)
        diff = abs(vol - exp)
        if diff <= exp * tol + 1e-9:
            st, rq = "ok", None
        elif board == "ALL" and T0_T_PLUS_OVERLAP[0] <= sd <= T0_T_PLUS_OVERLAP[1]:
            st, rq = "warn", None
        else:
            st, rq = "fail", [key]
        rows_out.append(_crow(sd, secid, board, iv, exp, vol, tol, st, f"history board {ref_board}",
                              "candles" if rq else None, rq, now))
    # trading days with history volume (reference board) but no candle, inside the candle file's span
    for (board, secid), (lo, hi) in span.items():
        for d, hb in hist.get(secid, {}).items():
            if not (lo <= d <= hi) or (board, secid, d) in have or (d.year, d.month) not in months_present:
                continue
            vol_ref = hb.get(board) if board != "ALL" else max(
                [v for b, v in hb.items() if b not in NON_MAIN_BOARDS] or [0.0])
            if vol_ref and vol_ref > 0:
                st = "missing" if engine != "futures" else "warn"
                rq = [f"{engine}/{market}/{board}/{secid}/{iv}/{y}"] if st == "missing" else None
                rows_out.append(_crow(d, secid, board, iv, vol_ref, 0.0, None, st, "history volume, no candles",
                                      "candles" if rq else None, rq, now))
    return pa.Table.from_pylist(rows_out + stale_rows, schema=SCHEMA)


def _crow(d, secid, board, iv, exp, act, tol, status, detail, rq_ds, rq_keys, now) -> dict:
    diff = None if exp is None or act is None else act - exp
    return {"date": d, "secid": secid, "boardid": board, "interval": iv, "expected": exp, "actual": act,
            "diff": diff, "rel_diff": _rel(diff, exp) if diff is not None else None, "tolerance": tol,
            "status": status, "detail": detail, "task_status": None, "requeue_dataset": rq_ds,
            "requeue_keys": rq_keys, "checked_at": now}


def _stale_split_rows(con, lake: Path, files: list[Path], engine: str, market: str, iv: int, y: int, now) -> list:
    """Share candles fetched before a split that happened after their first bar: ISS has rewritten them since."""
    if (engine, market) != ("stock", "shares"):
        return []
    sfiles = splits_file_candidates(lake)
    if not sfiles:
        return []
    splits: dict[str, list[dt.date]] = defaultdict(list)
    for s, d in con.execute(f"SELECT DISTINCT secid, tradedate FROM read_parquet({_sql_list(sfiles)}, "
                            f"union_by_name=true, hive_partitioning=false) WHERE secid IS NOT NULL").fetchall():
        if d is not None:
            splits[s].append(d)
    if not splits:
        return []
    from ..store import read_meta
    today = today_msk()
    out = []
    for f in files:
        secid = f.parent.name.split("=", 1)[1]
        board = f.parent.parent.name.split("=", 1)[1]
        if secid not in splits:
            continue
        fetched = (read_meta(f).get("full_fetched_at") or read_meta(f).get("fetched_at") or "")[:10]
        if not fetched:
            continue
        fetched_d = dt.date.fromisoformat(fetched)
        first_bar = con.execute(f"SELECT min(CAST(begin AS DATE)) FROM read_parquet('{f.as_posix()}', "
                                f"hive_partitioning=false)").fetchone()[0]
        for sp in splits[secid]:
            # the split (effective sp) was published after the fetch and affects bars before sp
            if fetched_d < sp <= today and first_bar is not None and first_bar < sp:
                out.append(_crow(sp, secid, board, iv, None, None, None, "stale_split",
                                 f"fetched {fetched_d}, split {sp}: ISS re-adjusted these candles", "candles",
                                 [f"{engine}/{market}/{board}/{secid}/{iv}/{y}"], now))
                break
    return out


# ── planning helpers (shared by the dataset and the standalone runner) ──────────────────────────────────────────────
def ticks_units(lake: Path, markets: list[str] | None = None) -> dict[tuple, float]:
    """{(market, y, m): newest input mtime} for every tick month present."""
    units: dict[tuple, float] = {}
    files = [tf for tf in derived.tick_files(lake, markets) if tf.market in TICK_MARKETS]
    for tf in files:
        k = (tf.market, tf.date.year, tf.date.month)
        units[k] = max(units.get(k, 0.0), tf.mtime)
    for tf in files:                     # the last week of a month also feeds the next month's first Monday
        d = tf.date + dt.timedelta(days=7)
        k = (tf.market, d.year, d.month)
        if d.month != tf.date.month and k in units:
            units[k] = max(units[k], tf.mtime)
    for (m, y, mo) in list(units):
        e, hm = TICK_MARKETS[m]
        units[(m, y, mo)] = max(units[(m, y, mo)], _mtime(
            lake / "history" / f"engine={e}" / f"market={hm}" / f"year={y}" / f"{y:04d}-{mo:02d}.parquet"))
    return units


def candle_units(lake: Path) -> dict[tuple, float]:
    """{(interval, engine, market, year): newest input mtime (candles, history of the year, splits)}."""
    units: dict[tuple, float] = {}
    base = lake / "candles"
    if not base.exists():
        return units
    for idir in os.scandir(base):
        if not idir.name.startswith("interval="):
            continue
        iv = int(idir.name.split("=", 1)[1])
        for edir in os.scandir(idir.path):
            if not edir.name.startswith("engine="):
                continue
            e = edir.name.split("=", 1)[1]
            for mdir in os.scandir(edir.path):
                if not mdir.name.startswith("market="):
                    continue
                m = mdir.name.split("=", 1)[1]
                if (e, m) in CANDLE_SKIP or iv not in (1, 10, 60, 24) or (e == "futures" and iv == 24):
                    continue
                for bdir in os.scandir(mdir.path):
                    for sdir in os.scandir(bdir.path):
                        for f in os.scandir(sdir.path):
                            if f.name.endswith(".parquet") and f.name[:-8].isdigit():
                                k = (iv, e, m, int(f.name[:-8]))
                                units[k] = max(units.get(k, 0.0), f.stat().st_mtime)
    hist_m: dict[tuple, float] = {}
    for (iv, e, m, y) in units:
        if (e, m, y) not in hist_m:
            hdir = lake / "history" / f"engine={e}" / f"market={m}" / f"year={y}"
            hist_m[(e, m, y)] = max([f.stat().st_mtime for f in os.scandir(hdir)] or [0.0]) if hdir.exists() else 0.0
    split_m = max([_mtime(f) for f in splits_file_candidates(lake)] or [0.0])
    for k in units:
        iv, e, m, y = k
        units[k] = max(units[k], hist_m[(e, m, y)], split_m if (e, m) == ("stock", "shares") else 0.0)
    return units


def unit_key(check: str, unit: tuple) -> str:
    if check == "ticks_vs_history":
        m, y, mo = unit
        return f"ticks/{m}/{y:04d}-{mo:02d}"
    iv, e, m, y = unit
    return f"candles/{iv}/{e}/{m}/{y}"


def unit_output(lake: Path, check: str, unit: tuple) -> Path:
    if check == "ticks_vs_history":
        m, y, mo = unit
        e, hm = TICK_MARKETS[m]
        return quality_path(lake, check, e, hm, y, f"{y:04d}-{mo:02d}")
    iv, e, m, y = unit
    return quality_path(lake, check, e, m, y, f"i{iv}")


def stale_units(lake: Path, checks=("ticks_vs_history", "candles_vs_history"), markets=None, force=False,
                since: dt.date | None = None) -> list[tuple[str, tuple]]:
    out = []
    if "ticks_vs_history" in checks:
        for u, mt in ticks_units(lake, markets).items():
            if since and dt.date(u[1], u[2], 1) < dt.date(since.year, since.month, 1):
                continue
            if force or _mtime(unit_output(lake, "ticks_vs_history", u)) < mt:
                out.append(("ticks_vs_history", u))
    if "candles_vs_history" in checks:
        for u, mt in candle_units(lake).items():
            if since and u[3] < since.year:
                continue
            if force or _mtime(unit_output(lake, "candles_vs_history", u)) < mt:
                out.append(("candles_vs_history", u))
    return out


def requeue_chunked(ctx: Ctx, dataset: str, keys: list[str], chunk: int = 500) -> int:
    """done/failed -> pending for the given keys (a re-plan of stale units is a refresh); SQLite has a variable limit."""
    n = 0
    for i in range(0, len(keys), chunk):
        n += ctx.state.requeue(dataset, keys[i:i + chunk])
    return n


def tick_keys_of_month(market: str, y: int, m: int) -> list[str]:
    first, last = _month_bounds(y, m)
    return [f"{market}/{(first + dt.timedelta(days=i)).isoformat()}" for i in range((last - first).days + 1)]


def run_unit(lake: Path, check: str, unit: tuple, statuses: dict[str, str] | None = None) -> tuple[int, dict]:
    """Compute and write one check unit. Returns (rows, {status: count})."""
    if check == "ticks_vs_history":
        m, y, mo = unit
        t = check_ticks_month(lake, m, y, mo, statuses)
    else:
        iv, e, m, y = unit
        t = check_candles_year(lake, iv, e, m, y)
    out = unit_output(lake, check, unit)
    counts: dict[str, int] = defaultdict(int)
    for s in t.column("status").to_pylist():
        counts[s] += 1
    if t.num_rows == 0:
        # nothing comparable (e.g. candles of a skipped market): leave a marker-free state, remove an old result
        if out.exists():
            out.unlink()
        return 0, {}
    write_parquet(out, t, {"dataset": "verify", "key": unit_key(check, unit), "check": check,
                           "counts": dict(counts)})
    return t.num_rows, dict(counts)


@register
class Verify(Dataset):
    name = "verify"
    lane = "ticks"
    description = "quality checks: ticks vs history NUMTRADES, candles vs history VOLUME, stale split candles"

    async def plan(self, ctx: Ctx, checks: list[str] | None = None, markets: list[str] | None = None,
                   since: str | None = None, force: bool = False, urgent: bool = False, **_) -> list[Task]:
        checks = checks or ["ticks_vs_history", "candles_vs_history"]
        units = await asyncio.to_thread(stale_units, ctx.paths.lake, checks, markets, force,
                                        dt.date.fromisoformat(since) if since else None)
        out = []
        for check, u in units:
            y = u[1] if check == "ticks_vs_history" else u[3]
            mo = u[2] if check == "ticks_vs_history" else 12
            pr = (-1e9 if urgent else 1.1e9) + (0 if check == "ticks_vs_history" else 5e7) + (2100 - y) * 100 + \
                (13 - mo)
            if check == "ticks_vs_history":
                params = {"check": check, "market": u[0], "year": u[1], "month": u[2]}
            else:
                params = {"check": check, "interval": u[0], "engine": u[1], "market": u[2], "year": u[3]}
            out.append(self.task(unit_key(check, u), pr, **params))
        n = requeue_chunked(ctx, self.name, [t.key for t in out])
        if n:
            ctx.extra.setdefault("plan_errors", []).append(f"requeued {n} stale verify tasks")
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        if p["check"] == "ticks_vs_history":
            unit = (p["market"], p["year"], p["month"])
            statuses = task_statuses(ctx.state.db, "ticks", tick_keys_of_month(*unit))
        else:
            unit = (p["interval"], p["engine"], p["market"], p["year"])
            statuses = None
        rows, counts = await asyncio.to_thread(run_unit, ctx.paths.lake, p["check"], unit, statuses)
        bad = {k: v for k, v in counts.items() if k in FAIL_STATUSES}
        if bad:
            ctx.extra["note"] = json.dumps(bad)
        return rows


def run_standalone(root=None, checks=("ticks_vs_history", "candles_vs_history"), markets=None, force=False,
                   since: dt.date | None = None, workers: int = 2) -> dict:
    """Run every stale check unit without the task queue (reads state read-only for tick task statuses)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from ..config import paths as get_paths
    p = get_paths(root)
    units = stale_units(p.lake, checks, markets, force, since)
    db = open_state_ro(p.state)
    statuses_by_unit = {}
    for check, u in units:
        if check == "ticks_vs_history":
            statuses_by_unit[(check, u)] = task_statuses(db, "ticks", tick_keys_of_month(*u))
    if db is not None:
        db.close()
    totals: dict[str, int] = defaultdict(int)
    stats = {"units": len(units), "rows": 0, "errors": 0}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(run_unit, p.lake, c, u, statuses_by_unit.get((c, u))): (c, u) for c, u in units}
        for fut in as_completed(futs):
            try:
                rows, counts = fut.result()
                stats["rows"] += rows
                for k, v in counts.items():
                    totals[k] += v
            except Exception as e:
                stats["errors"] += 1
                log.warning("verify %s %s failed: %r", *futs[fut], e)
    stats["statuses"] = dict(totals)
    return stats
