"""Bars 1/10/60 min built from the tick history (is_derived=1).

Input : lake/ticks/market={m}/year={Y}/{YYYY-MM-DD}.parquet          (dataset 'ticks', one file per market-day)
Output: lake/bars_from_ticks/interval={1|10|60}/market={m}/year={Y}/{YYYY-MM-DD}.parquet
        one output file per interval for every tick file (the three files of a day are always rebuilt together).

Why: official ISS candles start 2011-11-17 (60 min) / 2011-12-15 (1 min) and are not collected for every bond or
share; the tick history covers shares/bonds/FX since 2000, options since 2011, FORTS since 2014 (BACKFILL_PLAN §2.3).
These bars are ours, not ISS's: every file carries is_derived=1.

Bar definition (per secid x boardid x bucket; bucket = time_bucket(interval) of the naive Moscow trade time,
aligned to midnight like ISS 10/60-min candles):
    begin                      bucket start (naive MSK, like ISS candles `begin`)
    end                        time of the last trade in the bar (like ISS 60-min `end`)
    open/high/low/close        order-book trades (FORTS/options: OFFMARKETDEAL=0); order = (time, file order)
    volume                     pieces / contracts; FX: VOLCUR (units of the currency)
    value                      VALUE (shares, bonds: currency of settlement; repo); FX: INVCURVOL (RUB); FORTS: null
    numtrades                  order-book trades in the bar
    vwap                       sum(price*volume)/sum(volume) in price units (bonds: % of face)
    volume_b/_s, value_b/_s, numtrades_b/_s   aggressor side from BUYSELL (null before ~2010-12 and on FORTS)
    numtrades_off, volume_off  FORTS/options off-market (negotiated) deals, not in OHLC (ISS candles exclude them)
    first_tradeno/last_tradeno, session (TRADINGSESSION), trade_session_date (FORTS/options: the tick file date =
    trading session), yield_open/close, accint_close (bonds), reporate_open/close/wavg (repo markets),
    source_date (tick file date), truncated_day (FX before ~2018-12: only the first 5000 trades of the day exist),
    is_derived = 1
Invariant checked on every build (and by the test): sum(numtrades + numtrades_off) of every interval = rows of the tick
file; a mismatch fails the day (it stays stale and is retried).
Cost (measured, i7-8700K): a 4M-trade shares day = 9.7 CPU-s (5.2 s wall with 4 DuckDB threads), ~2.4 us per trade.

Runs three ways:
    python -m moexdata.derived [--root R] build [--markets bonds,shares] [--start D] [--end D] [--workers N]
        standalone, no task queue (does not touch state/); rebuilds only stale days (output missing or older than
        the tick file) -- resumable, safe next to the running collector lanes; runs at below-normal CPU priority
        (--normal-priority to keep it);
    python -m moexdata.derived [--root R] status      counts of tick days / built / stale per market;
    dataset 'bars_from_ticks' (registered from datasets/verify.py) for the task queue: plan -> run on lane 'ticks'.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from .config import paths as get_paths
from .store import read_meta, write_parquet

log = logging.getLogger("moexdata.derived")

DATASET = "bars_from_ticks"
INTERVALS = (1, 10, 60)
MARKET_ENGINE = {"shares": "stock", "bonds": "stock", "selt": "currency", "forts": "futures", "options": "futures",
                 "repo": "stock", "ccp": "stock", "gcc": "stock"}
# FORTS / options: the tick file date is the trading (clearing) session, trades start the evening before
SESSION_FILE_MARKETS = {"forts", "options"}
# build order when everything is stale (BACKFILL_PLAN §2.3: bonds and pre-2011 shares matter most)
MARKET_ORDER = {"bonds": 0, "shares": 1, "selt": 2, "forts": 3, "options": 4, "repo": 5, "ccp": 5, "gcc": 5}


@dataclass(frozen=True)
class TickFile:
    market: str
    date: dt.date
    path: Path
    mtime: float

    @property
    def key(self) -> str:
        return f"{self.market}/{self.date.isoformat()}"


def _arrow(rel) -> pa.Table:
    """DuckDB relation -> pyarrow Table across duckdb versions (1.0: .arrow() is a Table; 1.4+: a reader)."""
    for name in ("to_arrow_table", "fetch_arrow_table"):
        f = getattr(rel, name, None)
        if f is not None:
            return f()
    out = rel.arrow()
    return out.read_all() if hasattr(out, "read_all") else out


def lower_priority() -> None:
    """Run this process below normal CPU priority (the collector lanes keep theirs). Windows: BELOW_NORMAL class."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x00004000)
        else:
            os.nice(5)
    except Exception:        # never fatal
        pass


def tick_files(lake: Path, markets: list[str] | None = None, start: dt.date | None = None,
               end: dt.date | None = None) -> list[TickFile]:
    """Every tick file of the lake (os.scandir, cheap even for 100k files), filtered by market / date range."""
    out: list[TickFile] = []
    base = lake / "ticks"
    if not base.exists():
        return out
    for mdir in os.scandir(base):
        if not (mdir.is_dir() and mdir.name.startswith("market=")):
            continue
        m = mdir.name.split("=", 1)[1]
        if markets and m not in markets:
            continue
        for ydir in os.scandir(mdir.path):
            if not (ydir.is_dir() and ydir.name.startswith("year=")):
                continue
            for f in os.scandir(ydir.path):
                if not (f.is_file() and f.name.endswith(".parquet")):
                    continue
                try:
                    d = dt.date.fromisoformat(f.name[:-8])
                except ValueError:
                    continue
                if (start and d < start) or (end and d > end):
                    continue
                out.append(TickFile(m, d, Path(f.path), f.stat().st_mtime))
    return out


def out_path(lake: Path, market: str, d: dt.date, iv: int) -> Path:
    return lake / DATASET / f"interval={iv}" / f"market={market}" / f"year={d.year}" / f"{d.isoformat()}.parquet"


def is_stale(lake: Path, tf: TickFile) -> bool:
    """True when any interval file is missing or older than the tick file (the tick day was re-fetched)."""
    for iv in INTERVALS:
        try:
            if os.stat(out_path(lake, tf.market, tf.date, iv)).st_mtime < tf.mtime:
                return True
        except FileNotFoundError:
            return True
    return False


def _bars_sql(cols: set[str], iv: int, market: str, file_date: dt.date) -> str:
    """Aggregation of the temp table `t` (one tick file) into bars of `iv` minutes."""
    on = "NOT off"
    qty = "qty"
    agg = [
        "secid", "boardid",
        f"time_bucket(INTERVAL '{iv} minute', ts) AS begin",
        "max(ts) AS \"end\"",
        f"arg_min(price, (ts, rn)) FILTER (WHERE {on}) AS open",
        f"max(price) FILTER (WHERE {on}) AS high",
        f"min(price) FILTER (WHERE {on}) AS low",
        f"arg_max(price, (ts, rn)) FILTER (WHERE {on}) AS close",
        f"CAST(sum({qty}) FILTER (WHERE {on}) AS DOUBLE) AS volume",
        f"sum(val) FILTER (WHERE {on}) AS value",
        f"count(*) FILTER (WHERE {on}) AS numtrades",
        f"sum(price * {qty}) FILTER (WHERE {on}) / nullif(CAST(sum({qty}) FILTER (WHERE {on}) AS DOUBLE), 0) AS vwap",
        f"CAST(sum({qty}) FILTER (WHERE {on} AND bs = 'B') AS DOUBLE) AS volume_b",
        f"CAST(sum({qty}) FILTER (WHERE {on} AND bs = 'S') AS DOUBLE) AS volume_s",
        f"sum(val) FILTER (WHERE {on} AND bs = 'B') AS value_b",
        f"sum(val) FILTER (WHERE {on} AND bs = 'S') AS value_s",
        f"count(*) FILTER (WHERE {on} AND bs = 'B') AS numtrades_b",
        f"count(*) FILTER (WHERE {on} AND bs = 'S') AS numtrades_s",
        "count(*) FILTER (WHERE off) AS numtrades_off",
        f"CAST(sum({qty}) FILTER (WHERE off) AS DOUBLE) AS volume_off",
        "min(tn) AS first_tradeno", "max(tn) AS last_tradeno",
        "min(sess) AS session",
    ]
    if market in SESSION_FILE_MARKETS:
        agg.append(f"DATE '{file_date.isoformat()}' AS trade_session_date")
    else:
        agg.append("max(tsd) AS trade_session_date")
    if "yield" in cols:
        agg += [f"arg_min(yld, (ts, rn)) FILTER (WHERE {on}) AS yield_open",
                f"arg_max(yld, (ts, rn)) FILTER (WHERE {on}) AS yield_close"]
    if "accint" in cols:
        agg.append(f"arg_max(accint, (ts, rn)) FILTER (WHERE {on}) AS accint_close")
    if "reporate" in cols:
        agg += [f"arg_min(reporate, (ts, rn)) FILTER (WHERE {on}) AS reporate_open",
                f"arg_max(reporate, (ts, rn)) FILTER (WHERE {on}) AS reporate_close",
                f"sum(reporate * val) FILTER (WHERE {on}) / nullif(sum(val) FILTER (WHERE {on}), 0) AS reporate_wavg"]
    return (f"SELECT {', '.join(agg)} FROM t GROUP BY secid, boardid, begin "
            f"ORDER BY secid, boardid, begin")


def _load_ticks(con: duckdb.DuckDBPyConnection, path: Path) -> tuple[set[str], int]:
    """Temp table t(secid, boardid, ts, price, qty, val, bs, off, tn, rn, sess, tsd[, yld, accint, reporate])."""
    f = path.as_posix().replace("'", "''")
    cols = {r[0].lower() for r in con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{f}', hive_partitioning=false)").fetchall()}

    def c(name, expr=None, default="NULL"):
        return (expr or name) if name in cols else default

    qty = "quantity" if "quantity" in cols else ("volcur" if "volcur" in cols else "NULL")
    val = "value" if "value" in cols else ("invcurvol" if "invcurvol" in cols else "NULL")
    sel = [
        "secid", c("boardid", default="NULL::VARCHAR") + " AS boardid",
        "tradedate + CAST(tradetime AS TIME) AS ts",
        "price", f"{qty} AS qty", f"CAST({val} AS DOUBLE) AS val",
        c("buysell", default="NULL::VARCHAR") + " AS bs",
        c("offmarketdeal", "coalesce(offmarketdeal, 0) = 1", "false") + " AS off",
        c("tradeno", default="NULL::BIGINT") + " AS tn",
        "file_row_number AS rn",
        c("tradingsession", default="NULL::BIGINT") + " AS sess",
        c("trade_session_date", default="NULL::DATE") + " AS tsd",
    ]
    if "yield" in cols:
        sel.append('"yield" AS yld')
    if "accint" in cols:
        sel.append("accint")
    if "reporate" in cols:
        sel.append("reporate")
    con.execute("DROP TABLE IF EXISTS t")
    con.execute(f"CREATE TEMP TABLE t AS SELECT {', '.join(sel)} FROM read_parquet('{f}', hive_partitioning=false, "
                f"file_row_number=true)")
    n = con.execute("SELECT count(*) FROM t").fetchone()[0]
    return cols, n


def _to_ms(table: pa.Table) -> pa.Table:
    """Lake convention: datetimes as timestamp[ms] (naive Moscow time)."""
    for i, f in enumerate(table.schema):
        if pa.types.is_timestamp(f.type) and f.type.unit != "ms":
            table = table.set_column(i, f.name, table.column(i).cast(pa.timestamp("ms")))
    return table


def build_day(lake: Path, tf: TickFile, threads: int = 2, memory_limit: str = "2GB") -> dict[int, int]:
    """Build the three interval files of one tick file. Returns {interval: bars}. Synchronous (CPU)."""
    meta = read_meta(tf.path)
    truncated = bool(meta.get("truncated"))
    con = duckdb.connect()
    try:
        con.execute(f"SET threads={int(threads)}")
        con.execute(f"SET memory_limit='{memory_limit}'")
        cols, n = _load_ticks(con, tf.path)
        out = {}
        for iv in INTERVALS:
            table = _arrow(con.sql(_bars_sql(cols, iv, tf.market, tf.date)))
            got = sum(x or 0 for x in table.column("numtrades").to_pylist()) + \
                sum(x or 0 for x in table.column("numtrades_off").to_pylist())
            if got != n:        # every tick must land in exactly one bar (a NULL time would be lost)
                raise RuntimeError(f"bars {tf.key} i{iv}: {got} trades in bars != {n} ticks")
            table = table.append_column("source_date", pa.array([tf.date] * table.num_rows, pa.date32()))
            table = table.append_column("truncated_day", pa.array([truncated] * table.num_rows, pa.bool_()))
            table = table.append_column("is_derived", pa.array([1] * table.num_rows, pa.int8()))
            table = _to_ms(table)
            write_parquet(out_path(lake, tf.market, tf.date, iv), table,
                          {"dataset": DATASET, "key": tf.key, "interval": iv, "is_derived": 1,
                           "src": tf.path.relative_to(lake).as_posix(), "src_rows": n,
                           "src_mtime": tf.mtime, "truncated": truncated})
            out[iv] = table.num_rows
        return out
    finally:
        con.close()


def build(root: str | Path | None = None, markets: list[str] | None = None, start: dt.date | None = None,
          end: dt.date | None = None, workers: int = 2, force: bool = False, limit: int | None = None,
          threads: int = 2) -> dict:
    """Standalone rebuild of every stale day (no task queue). Returns counters."""
    p = get_paths(root)
    files = tick_files(p.lake, markets, start, end)
    todo = [tf for tf in files if force or is_stale(p.lake, tf)]
    # bonds first, then pre-2011 shares, newest dates first inside a market
    todo.sort(key=lambda tf: (MARKET_ORDER.get(tf.market, 9) if not (tf.market == "shares" and tf.date.year < 2011)
                              else 0.5, -tf.date.toordinal()))
    if limit:
        todo = todo[:limit]
    stats = {"tick_days": len(files), "stale": len(todo), "built": 0, "bars": 0, "errors": 0}
    log.info("bars_from_ticks: %d tick days, %d to build", len(files), len(todo))
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(build_day, p.lake, tf, threads): tf for tf in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            tf = futs[fut]
            try:
                res = fut.result()
                stats["built"] += 1
                stats["bars"] += sum(res.values())
            except Exception as e:     # one bad day must not stop the rest; it stays stale and is retried next run
                stats["errors"] += 1
                log.warning("bars %s failed: %r", tf.key, e)
            if i % 200 == 0:
                log.info("bars_from_ticks: %d/%d days, %.1f days/s", i, len(todo), i / (time.monotonic() - t0))
    return stats


def status(root: str | Path | None = None) -> list[tuple]:
    p = get_paths(root)
    files = tick_files(p.lake)
    by: dict[str, list[int]] = {}
    for tf in files:
        s = by.setdefault(tf.market, [0, 0])
        s[0] += 1
        s[1] += is_stale(p.lake, tf)
    return [(m, n, n - st, st) for m, (n, st) in sorted(by.items())]


# ── queue dataset (registered from datasets/verify.py so the runner imports it) ──────────────────────────────────────
def make_dataset():
    from .datasets.base import Dataset, register

    @register
    class BarsFromTicks(Dataset):
        name = DATASET
        lane = "ticks"
        description = "1/10/60-min bars built from tick history (is_derived=1), per market-day"

        async def plan(self, ctx, markets: list[str] | None = None, start: str | None = None, end: str | None = None,
                       urgent: bool = False, **_) -> list:
            """One task per stale tick day. Stale days whose task is already done are sent back to pending."""
            files = tick_files(ctx.paths.lake, markets, dt.date.fromisoformat(start) if start else None,
                               dt.date.fromisoformat(end) if end else None)
            out = []
            for tf in files:
                if not is_stale(ctx.paths.lake, tf):
                    continue
                band = MARKET_ORDER.get(tf.market, 9) if not (tf.market == "shares" and tf.date.year < 2011) else 0
                # lane 'ticks': after every tick download (< 1e8) unless urgent
                pr = (-1e9 if urgent else 1e9) + band * 1e7 + (2100 - tf.date.year) * 1e4 + \
                    (400 - tf.date.timetuple().tm_yday)
                out.append(self.task(tf.key, pr, market=tf.market, date=tf.date.isoformat()))
            keys = [t.key for t in out]
            n = sum(ctx.state.requeue(self.name, keys[i:i + 500]) for i in range(0, len(keys), 500))
            if n:
                ctx.extra.setdefault("plan_errors", []).append(f"requeued {n} stale {self.name} tasks")
            return out

        async def run(self, ctx, task) -> int:
            m, d = task.p["market"], dt.date.fromisoformat(task.p["date"])
            f = ctx.paths.lake / "ticks" / f"market={m}" / f"year={d.year}" / f"{d.isoformat()}.parquet"
            if not f.exists():
                return 0                  # the tick day has no trades / was never fetched: nothing to derive
            tf = TickFile(m, d, f, f.stat().st_mtime)
            res = await asyncio.to_thread(build_day, ctx.paths.lake, tf)
            return sum(res.values())

    return BarsFromTicks


# ── CLI ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m moexdata.derived")
    ap.add_argument("--root", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="rebuild stale bar days from ticks")
    b.add_argument("--markets", default=None, help="comma list (default: all)")
    b.add_argument("--start", default=None)
    b.add_argument("--end", default=None)
    b.add_argument("--workers", type=int, default=2)
    b.add_argument("--threads", type=int, default=2, help="DuckDB threads per worker")
    b.add_argument("--limit", type=int, default=None)
    b.add_argument("--force", action="store_true")
    b.add_argument("--normal-priority", action="store_true", help="do not lower the process CPU priority")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.cmd == "build":
        if not a.normal_priority:
            lower_priority()
        st = build(a.root, a.markets.split(",") if a.markets else None,
                   dt.date.fromisoformat(a.start) if a.start else None,
                   dt.date.fromisoformat(a.end) if a.end else None, a.workers, a.force, a.limit, a.threads)
        print(json.dumps(st))
        return 1 if st["errors"] else 0
    if a.cmd == "status":
        print(f"{'market':8} {'tick_days':>10} {'built':>8} {'stale':>8}")
        for m, n, built, stale in status(a.root):
            print(f"{m:8} {n:10d} {built:8d} {stale:8d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
