"""Test of the catalog module: moexdata/catalog.py, moexdata/derived.py, moexdata/datasets/verify.py.

Plain script, exit code 0 = pass:
    .venv/Scripts/python.exe moex_data/tests/test_catalog.py [--root DIR] [--fetch-only]

1. Fixtures (real ISS data fetched once into the scratch root at 2 req/s, skipped when present; ~220 requests on an
   empty root): listing stock/shares; totals 2026-08 and 2026-09; ticks shares 2005-06-01, bonds 2004-06-01, selt
   2015-06-01 (truncated FX day), options 2012-03-01; the history of the same dates; shares history on the GMKN split
   (2024-04-01, 2024-04-08 whole market + GMKN 2024-03..04 by security) and on the fund migration (2026-06-19/22);
   Si futures history 2026-05..09 by contract; candles GMKN/SBER 24, SBER 60 (2024), SiU6/SiZ6 60 (2026);
   refdata layout (lake/refdata/{splits,changeover,series_forts,dailytable,index}); security cards of 4 secids
   (lake/ref_cards/...); IMOEX membership (lake/index_tickers). Plus two synthetic lake tables (hive-key collision).
2. Offline checks: bars from ticks (queue dataset run by the real lane runner) vs the tick files, verify results vs
   known facts (ISS_API §9.3), catalog views and derived tables (types, keys, UTC, splits, rolls, tiers).
3. Synthetic stale-split check on a separate root.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import os
import shutil
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))

DEFAULT_ROOT = Path(os.environ.get("TEMP", "C:/tmp")) / "agent_tests" / "catalog"

import duckdb  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.compute as pc  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

from moexdata import catalog, derived  # noqa: E402
from moexdata.blocks import block_table, concat  # noqa: E402
from moexdata.config import paths as get_paths  # noqa: E402
from moexdata.datasets import REGISTRY, Ctx  # noqa: E402
from moexdata.datasets import verify as V  # noqa: E402
from moexdata.datasets.base import pages_cursor  # noqa: E402
from moexdata.http import Client  # noqa: E402
from moexdata.runner import run_lane  # noqa: E402
from moexdata.state import State, Task  # noqa: E402
from moexdata.store import lake_file, read_meta, write_parquet  # noqa: E402

FAILS: list[str] = []


def check(cond, msg: str) -> bool:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)
    return bool(cond)


# ── fixtures ───────────────────────────────────────────────────────────────────────────────────────────────────────
def _task(ds: str, key: str, **params) -> Task:
    return Task(ds, key, REGISTRY[ds].lane, 0, params)


def _history_task(engine, market, lo, hi, extra=None) -> Task:
    d0 = dt.date.fromisoformat(lo)
    return _task("history", f"{engine}/{market}/{d0:%Y-%m}", engine=engine, market=market, year=d0.year,
                 month=d0.month, lo=lo, hi=hi, extra=extra or {})


FIXTURE_TASKS = [
    # (expected output relative to lake, task)
    ("listing/engine=stock/market=shares/listing.parquet", _task("listing", "stock/shares", engine="stock",
                                                                  market="shares")),
    ("listing/engine=stock/market=bonds/listing.parquet", _task("listing", "stock/bonds", engine="stock",
                                                                 market="bonds")),
    ("totals/year=2026/2026-08.parquet", _task("totals", "2026-08", year=2026, month=8)),
    ("totals/year=2026/2026-09.parquet", _task("totals", "2026-09", year=2026, month=9)),
    ("ticks/market=shares/year=2005/2005-06-01.parquet",
     _task("ticks", "shares/2005-06-01", market="shares", engine="stock", date="2005-06-01")),
    ("ticks/market=bonds/year=2004/2004-06-01.parquet",
     _task("ticks", "bonds/2004-06-01", market="bonds", engine="stock", date="2004-06-01")),
    ("ticks/market=selt/year=2015/2015-06-01.parquet",
     _task("ticks", "selt/2015-06-01", market="selt", engine="currency", date="2015-06-01")),
    ("ticks/market=options/year=2012/2012-03-01.parquet",
     _task("ticks", "options/2012-03-01", market="options", engine="futures", date="2012-03-01")),
    ("history/engine=stock/market=shares/year=2005/2005-06.parquet",
     _history_task("stock", "shares", "2005-06-01", "2005-06-01")),
    ("history/engine=stock/market=bonds/year=2004/2004-06.parquet",
     _history_task("stock", "bonds", "2004-06-01", "2004-06-01")),
    ("history/engine=currency/market=selt/year=2015/2015-06.parquet",
     _history_task("currency", "selt", "2015-06-01", "2015-06-01")),
    ("history/engine=futures/market=options/year=2012/2012-03.parquet",
     _history_task("futures", "options", "2012-03-01", "2012-03-01", {"numtrades": 1})),
    ("candles/interval=24/engine=stock/market=shares/board=ALL/secid=GMKN/2024.parquet",
     _task("candles", "stock/shares/ALL/GMKN/24/2024", engine="stock", market="shares", board=None, secid="GMKN",
           interval=24, year=2024)),
    ("candles/interval=24/engine=stock/market=shares/board=ALL/secid=SBER/2024.parquet",
     _task("candles", "stock/shares/ALL/SBER/24/2024", engine="stock", market="shares", board=None, secid="SBER",
           interval=24, year=2024)),
    ("candles/interval=60/engine=stock/market=shares/board=ALL/secid=SBER/2024.parquet",
     _task("candles", "stock/shares/ALL/SBER/60/2024", engine="stock", market="shares", board=None, secid="SBER",
           interval=60, year=2024)),
    ("candles/interval=60/engine=futures/market=forts/board=ALL/secid=SiU6/2026.parquet",
     _task("candles", "futures/forts/ALL/SiU6/60/2026", engine="futures", market="forts", board=None, secid="SiU6",
           interval=60, year=2026)),
    ("candles/interval=60/engine=futures/market=forts/board=ALL/secid=SiZ6/2026.parquet",
     _task("candles", "futures/forts/ALL/SiZ6/60/2026", engine="futures", market="forts", board=None, secid="SiZ6",
           interval=60, year=2026)),
]
SPLIT_DAYS = ("2024-04-01", "2024-04-08")          # GMKN 1:100 on 2024-04-08, no trades 04-02..04-05
FUND_DAYS = ("2026-06-19", "2026-06-22")           # funds TQTF/TQIF -> TQBR on 2026-06-22
SI_CONTRACTS = ["SiM6", "SiU6", "SiZ6", "SiH7"]
SI_RANGE = ("2026-05-04", "2026-09-25")
CARD_SECIDS = ["SBER", "GMKN", "TMOS", "SU26238RMFS4"]


def _move(lake: Path, new: str, olds: list[str]) -> bool:
    """Move a fixture file of an older layout of this test to its current place (no re-fetch)."""
    f = lake / new
    if f.exists():
        return True
    for old in olds:
        fo = lake / old
        if fo.exists():
            f.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(fo), str(f))
            return True
    return False


async def _fetch_extra(ctx: Ctx, lake: Path) -> None:
    p = ctx.paths
    # layout of the refdata module: one top-level lake directory per table, lake/ref_<table>[/engine={e}]/<table>.parquet
    simple = [
        ("ref_splits/splits.parquet", ["refdata/splits/splits.parquet", "splits/splits.parquet"],
         "/statistics/engines/stock/splits", {}, "splits"),
        ("ref_changeover/changeover.parquet", ["refdata/changeover/changeover.parquet", "changeover/changeover.parquet"],
         "/history/engines/stock/markets/shares/securities/changeover", {}, "changeover"),
        ("ref_futures_series/futures_series.parquet", ["refdata/series_forts/series_forts.parquet",
                                                       "futures_series/asset=Si/series.parquet"],
         "/statistics/engines/futures/markets/forts/series", {"asset_code": "Si", "show_expired": 1}, "series"),
    ]
    for rel, olds, path, params, block in simple:
        if not _move(lake, rel, olds):
            doc = await ctx.get("iss", path, params)
            write_parquet(lake / rel, block_table(doc, block), {"dataset": "refdata", "src": path, "fixture": True})
    for eng in ("stock", "currency", "futures"):
        rel = f"ref_dailytable/engine={eng}/dailytable.parquet"
        if not _move(lake, rel, [f"refdata/dailytable/engine={eng}/dailytable.parquet",
                                 f"engines/engine={eng}/dailytable.parquet"]):
            doc = await ctx.get("iss", f"/engines/{eng}")
            write_parquet(lake / rel, block_table(doc, "dailytable"), {"dataset": "refdata", "src": f"/engines/{eng}"})
    # security cards in the ref_cards_* layout of the refdata module
    for t in ("description", "boards"):
        _move(lake, f"ref_cards_{t}/grp=shares/b000.parquet", [f"ref_cards/{t}/grp=shares/b000.parquet"])
    for old in ("splits", "changeover", "futures_series", "engines", "refdata", "ref_cards"):
        shutil.rmtree(lake / old, ignore_errors=True)
    dfile = lake / "ref_cards_description" / "grp=shares" / "b000.parquet"
    if not dfile.exists():
        descs, boards = [], []
        for s in CARD_SECIDS:
            doc = await ctx.get("iss", f"/securities/{s}", {"iss.only": "description,boards"})
            d, b = block_table(doc, "description"), block_table(doc, "boards")
            descs.append(d.add_column(0, "secid", pa.array([s] * d.num_rows, pa.string())))
            boards.append(b.add_column(0, "req_secid", pa.array([s] * b.num_rows, pa.string())))
        write_parquet(dfile, concat(descs), {"dataset": "ref_cards", "fixture": True})
        write_parquet(lake / "ref_cards_boards" / "grp=shares" / "b000.parquet", concat(boards),
                      {"dataset": "ref_cards", "fixture": True})
    # synthetic multi-table directories: plain sub-directories, a table-like hive key, files of different schemas
    for rel, tab in (("zz_tables/alpha/alpha.parquet", pa.table({"a": [1]})),
                     ("zz_tables/beta/engine=stock/beta.parquet", pa.table({"b": ["x"]})),
                     ("zz_blocks/block=one/year=2026/2026-09.parquet", pa.table({"x": [1.5]})),
                     ("zz_blocks/block=two/year=2026/2026-09.parquet", pa.table({"y": ["q"], "z": [2]})),
                     ("zz_multi/first.parquet", pa.table({"k": [1]})),
                     ("zz_multi/second.parquet", pa.table({"m": ["s"]}))):
        if not (lake / rel).exists():
            write_parquet(lake / rel, tab, {"dataset": rel.split("/")[0], "synthetic": 1})
    # IMOEX membership intervals
    if not (lake / "index_tickers").exists() and "index_tickers" in REGISTRY:
        try:
            await REGISTRY["index_tickers"].run(ctx, _task("index_tickers", "IMOEX", indexid="IMOEX"))
        except Exception as e:      # optional input of the tiers
            print("index_tickers fixture skipped:", e)
    hpath = "/history/engines/stock/markets/shares/securities"
    # shares history of two split days (whole market)
    f = lake / "history" / "engine=stock" / "market=shares" / "year=2024" / "2024-04.parquet"
    if not f.exists():
        t = concat([await pages_cursor(ctx, "iss", hpath, {"date": d}, "history") for d in SPLIT_DAYS])
        write_parquet(f, t, {"dataset": "history", "key": "stock/shares/2024-04", "src": hpath, "fixture": "2 days"})
    # GMKN by security around the split: March into 2024-03, the other April days appended to 2024-04
    f3 = lake / "history" / "engine=stock" / "market=shares" / "year=2024" / "2024-03.parquet"
    if not f3.exists():
        g = await pages_cursor(ctx, "iss", f"{hpath}/GMKN", {"from": "2024-03-01", "till": "2024-04-30"}, "history")
        mar = g.filter(pc.less(g.column("tradedate"), pa.scalar(dt.date(2024, 4, 1), pa.date32())))
        split_days = pa.array([dt.date.fromisoformat(x) for x in SPLIT_DAYS], pa.date32())
        apr_new = g.filter(pc.and_(pc.greater_equal(g.column("tradedate"), pa.scalar(dt.date(2024, 4, 1), pa.date32())),
                                   pc.invert(pc.is_in(g.column("tradedate"), value_set=split_days))))
        apr = pq.read_table(f).replace_schema_metadata(None)
        keep = pc.or_(pc.not_equal(apr.column("secid"), "GMKN"), pc.is_in(apr.column("tradedate"), value_set=split_days))
        apr = concat([apr.filter(keep), apr_new])
        write_parquet(f, apr, {"dataset": "history", "key": "stock/shares/2024-04", "fixture": "2 days + GMKN"})
        write_parquet(f3, mar, {"dataset": "history", "key": "stock/shares/2024-03", "fixture": "GMKN only"})
    # fund migration days (whole market)
    f6 = lake / "history" / "engine=stock" / "market=shares" / "year=2026" / "2026-06.parquet"
    if not f6.exists():
        t = concat([await pages_cursor(ctx, "iss", hpath, {"date": d}, "history") for d in FUND_DAYS])
        write_parquet(f6, t, {"dataset": "history", "key": "stock/shares/2026-06", "fixture": "2 days"})
    # Si futures daily history, per contract, split into the monthly files of the by-date history layout
    months_dir = lake / "history" / "engine=futures" / "market=forts" / "year=2026"
    if not months_dir.exists():
        tabs = []
        for s in SI_CONTRACTS:
            tabs.append(await pages_cursor(ctx, "iss", f"/history/engines/futures/markets/forts/securities/{s}",
                                           {"from": SI_RANGE[0], "till": SI_RANGE[1]}, "history"))
        t = concat(tabs)
        months = sorted({(d.year, d.month) for d in t.column("tradedate").to_pylist()})
        for y, m in months:
            mask = pc.and_(pc.equal(pc.year(t.column("tradedate")), y), pc.equal(pc.month(t.column("tradedate")), m))
            write_parquet(lake_file(p, "history", "engine=futures", "market=forts", f"year={y}",
                                    name=f"{y:04d}-{m:02d}"), t.filter(mask),
                          {"dataset": "history", "key": f"futures/forts/{y:04d}-{m:02d}", "fixture": "by-contract"})
    # synthetic: a hive key that repeats a file column (the file's value must win)
    f = lake / "zz_collide" / "ticker=si" / "year=2026" / "2026-09.parquet"
    if not f.exists():
        write_parquet(f, pa.table({"ticker": ["SI", "SI"], "v": [1, 2]}), {"dataset": "zz_collide", "synthetic": 1})


async def fetch_fixtures(root: Path) -> int:
    p = get_paths(root)
    state = State(p.state / "tasks.sqlite")
    client = Client("iss", rate=2)
    ctx = Ctx(p, state, {"iss": client})
    try:
        for rel, t in FIXTURE_TASKS:
            if (p.lake / rel).exists():
                continue
            ctx.requests = 0
            n = await REGISTRY[t.dataset].run(ctx, t)
            print(f"fixture {t.dataset} {t.key}: {n} rows, {ctx.requests} requests")
        await _fetch_extra(ctx, p.lake)
    finally:
        await client.aclose()
        state.close()
    print("fixture requests (this run):", client.stats.as_dict())
    return client.stats.requests


# ── offline checks ─────────────────────────────────────────────────────────────────────────────────────────────────
def q1(con, sql: str, *args):
    return con.execute(sql, list(args)).fetchone()


def test_bars(root: Path) -> None:
    print("== bars_from_ticks (queue dataset through the real lane runner)")
    p = get_paths(root)
    lake = p.lake
    # force a rebuild through the queue: make every bar file older than its tick file
    for tf in derived.tick_files(lake):
        for iv in derived.INTERVALS:
            o = derived.out_path(lake, tf.market, tf.date, iv)
            if o.exists():
                os.utime(o, (tf.mtime - 10, tf.mtime - 10))
    state = State(p.state / "tasks.sqlite")
    ctx = Ctx(p, state, {})
    tasks = asyncio.run(REGISTRY["bars_from_ticks"].plan(ctx))
    state.add(tasks)
    state.close()
    check(len(tasks) == 4, f"plan bars_from_ticks: 4 stale tick days -> {len(tasks)} tasks")
    res = asyncio.run(run_lane("ticks", 2, 2, ["bars_from_ticks"], str(root)))
    check(res["done"] == 4 and res["failed"] == 0 and res["retry"] == 0, f"lane run: {res}")
    state = State(p.state / "tasks.sqlite")
    ctx = Ctx(p, state, {})
    again = asyncio.run(REGISTRY["bars_from_ticks"].plan(ctx))
    state.close()
    check(len(again) == 0, f"re-plan after the run: nothing stale ({len(again)})")
    con = duckdb.connect()
    for tf in derived.tick_files(lake):
        n_ticks = pq.read_metadata(tf.path).num_rows
        meta = read_meta(tf.path)
        vols = {}
        for iv in derived.INTERVALS:
            f = derived.out_path(lake, tf.market, tf.date, iv).as_posix()
            t = pq.read_table(f)
            s = t.schema
            n = q1(con, f"SELECT sum(numtrades) + sum(numtrades_off), count(*), count(DISTINCT (secid, boardid, begin)),"
                        f" count(*) FILTER (WHERE low > least(open, close) OR high < greatest(open, close)), "
                        f"min(is_derived), max(is_derived), sum(volume), bool_and(truncated_day) FROM '{f}'")
            check(n[0] == n_ticks, f"{tf.key} i{iv}: trades in bars {n[0]} = tick rows {n_ticks}")
            check(n[1] == n[2], f"{tf.key} i{iv}: (secid, boardid, begin) unique ({n[1]} bars)")
            check(n[3] == 0, f"{tf.key} i{iv}: low <= open/close <= high")
            check(n[4] == 1 and n[5] == 1, f"{tf.key} i{iv}: is_derived = 1")
            check(s.field("begin").type == pa.timestamp("ms") and s.field("volume").type == pa.float64(),
                  f"{tf.key} i{iv}: begin timestamp[ms], volume double")
            check(bool(n[7]) == bool(meta.get("truncated")), f"{tf.key} i{iv}: truncated_day = tick file flag "
                                                              f"({meta.get('truncated')})")
            vols[iv] = n[6]
            if iv == 60:
                buckets = q1(con, f"SELECT count(*) FILTER (WHERE minute(begin) <> 0 OR second(begin) <> 0) FROM '{f}'")
                check(buckets[0] == 0, f"{tf.key}: 60-min bars aligned to the hour")
        check(len({round(v or 0, 3) for v in vols.values()}) == 1, f"{tf.key}: volume equal across intervals {vols}")
        if tf.market == "options":
            r = q1(con, f"SELECT min(trade_session_date), max(trade_session_date), min(CAST(begin AS DATE)) FROM "
                        f"'{derived.out_path(lake, tf.market, tf.date, 1).as_posix()}'")
            check(r[0] == r[1] == tf.date, f"options: trade_session_date = file date {r[:2]}")
            check(r[2] < tf.date, f"options: bars of the previous evening belong to the session ({r[2]})")
        if tf.market == "shares":
            r = q1(con, f"SELECT sum(numtrades_b) + sum(numtrades_s), sum(numtrades) FROM "
                        f"'{derived.out_path(lake, tf.market, tf.date, 10).as_posix()}'")
            check(r[0] == 0, f"shares 2005: BUYSELL is null before 2010-12 -> no aggressor split ({r[0]})")
    con.close()


def test_verify(root: Path) -> None:
    print("== verify (queue dataset through the real lane runner)")
    p = get_paths(root)
    lake = p.lake
    shutil.rmtree(lake / "quality", ignore_errors=True)
    state = State(p.state / "tasks.sqlite")
    ctx = Ctx(p, state, {})
    tasks = asyncio.run(REGISTRY["verify"].plan(ctx))
    state.add(tasks)
    state.close()
    keys = sorted(t.key for t in tasks)
    print("   verify tasks:", keys)
    check("ticks/shares/2005-06" in keys and "candles/60/futures/forts/2026" in keys, "plan has ticks and candles units")
    res = asyncio.run(run_lane("ticks", 2, 2, ["verify"], str(root)))
    check(res["failed"] == 0 and res["retry"] == 0 and res["done"] == len(tasks), f"lane run: {res}")
    state = State(p.state / "tasks.sqlite")
    again = asyncio.run(REGISTRY["verify"].plan(Ctx(p, state, {})))
    state.close()
    check(len(again) == 0, f"re-plan: nothing stale ({len(again)})")
    con = duckdb.connect()
    g = (lake / "quality").as_posix() + "/**/*.parquet"
    rel = f"read_parquet('{g}', hive_partitioning=true, union_by_name=true)"

    def day(check_name, market, d, board="ALL"):
        return q1(con, f"SELECT expected, actual, status, requeue_keys FROM {rel} WHERE check_name = ? AND market = ? "
                       f"AND \"date\" = ? AND boardid = ?", check_name, market, dt.date.fromisoformat(d), board)

    r = day("ticks_vs_history", "stock.shares", "2005-06-01")
    check(r and r[0] == 35886 and r[1] == 35876 and r[2] == "ok", f"shares 2005-06-01: 35876 of 35886, ok (<0.05 %) {r}")
    r = day("ticks_vs_history", "futures.options", "2012-03-01")
    check(r and r[1] - r[0] == 2 and r[2] == "warn", f"options 2012-03-01: +2 -> warn {r}")
    r = day("ticks_vs_history", "currency.selt", "2015-06-01")
    check(r and r[1] == 5000 and r[2] == "truncated", f"selt 2015-06-01: truncated day {r}")
    r = day("ticks_vs_history", "stock.bonds", "2004-06-01")
    check(r and r[2] in ("ok", "warn"), f"bonds 2004-06-01 {r}")
    # candles vs history
    for secid, d in (("GMKN", "2024-04-01"), ("GMKN", "2024-04-08"), ("SBER", "2024-04-01"), ("SBER", "2024-04-08")):
        r = q1(con, f"SELECT expected, actual, status FROM {rel} WHERE check_name = 'candles_vs_history' "
                    f"AND interval = 24 AND secid = ? AND \"date\" = ?", secid, dt.date.fromisoformat(d))
        check(r and r[2] == "ok" and abs(r[0] - r[1]) <= r[0] * 0.001, f"daily candle {secid} {d} vs history {r}")
    r = q1(con, f"SELECT expected, actual, status FROM {rel} WHERE check_name = 'candles_vs_history' AND interval = 60 "
                f"AND secid = 'SBER' AND \"date\" = DATE '2024-04-01'")
    check(r and r[2] == "ok", f"SBER 60-min 2024-04-01 = history volume {r}")
    r = q1(con, f"SELECT count(*), list(DISTINCT requeue_keys[1] ORDER BY requeue_keys[1]) FROM {rel} "
                f"WHERE check_name = 'candles_vs_history' AND secid = 'SBER' AND status = 'extra'")
    check(r[0] > 0 and r[1] == ["stock/shares/2024-03", "stock/shares/2024-04"],
          f"SBER days missing in the GMKN-only / 2-day history fixture -> extra + requeue history {r}")
    r = q1(con, f"SELECT count(*) FROM {rel} WHERE check_name = 'candles_vs_history' AND secid = 'SBER' "
                f"AND status = 'no_reference' AND \"date\" = DATE '2024-01-01'")
    check(r[0] >= 1, "SBER January: history month not in the lake -> no_reference")
    r = q1(con, f"SELECT count(*), count(*) FILTER (WHERE status = 'ok'), min(actual / expected), "
                f"max(actual / expected) FROM {rel} WHERE check_name = 'candles_vs_history' AND market = 'futures.forts' "
                f"AND expected > 0")
    check(r[0] > 50 and r[1] >= 0.9 * r[0], f"FORTS 60-min candles/history ratio in [0.5, 1.001] on >= 90 % days {r}")
    r = q1(con, f"SELECT count(*) FROM {rel} WHERE status = 'fail'")
    check(r[0] == 0, f"no 'fail' rows on real data ({r[0]})")
    keys = catalog.requeue_keys(root)
    check(keys.get("history") == ["stock/shares/2024-03", "stock/shares/2024-04"] and set(keys) == {"history"},
          f"requeue_keys: {keys}")
    con.close()


def test_stale_split(root: Path) -> None:
    print("== stale split (synthetic root)")
    r2 = Path(str(root) + "_synthetic")
    shutil.rmtree(r2, ignore_errors=True)
    p2 = get_paths(r2)
    src = get_paths(root).lake / "ref_splits" / "splits.parquet"
    dst = p2.lake / "ref_splits" / "splits.parquet"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(src, dst)
    t = pa.table({"open": [100.0], "close": [101.0], "high": [102.0], "low": [99.0], "value": [1e6], "volume": [1e4],
                  "begin": pa.array([dt.datetime(2023, 6, 1)], pa.timestamp("ms")),
                  "end": pa.array([dt.datetime(2023, 6, 1, 23, 59, 59)], pa.timestamp("ms"))})
    f = lake_file(p2, "candles", "interval=24", "engine=stock", "market=shares", "board=ALL", "secid=GMKN", name="2023")
    write_parquet(f, t, {"dataset": "candles", "fetched_at": "2024-01-15T00:00:00+00:00"})
    out = V.check_candles_year(p2.lake, 24, "stock", "shares", 2023)
    rows = [r for r in out.to_pylist() if r["status"] == "stale_split"]
    check(len(rows) == 1 and rows[0]["requeue_keys"] == ["stock/shares/ALL/GMKN/24/2023"]
          and rows[0]["date"] == dt.date(2024, 4, 8), f"GMKN 2023 candles fetched before the 2024-04-08 split: {rows}")
    write_parquet(f, t, {"dataset": "candles"})           # fetched now -> not stale
    out = V.check_candles_year(p2.lake, 24, "stock", "shares", 2023)
    check(not [r for r in out.to_pylist() if r["status"] == "stale_split"], "re-fetched file is not stale")
    shutil.rmtree(r2, ignore_errors=True)


def test_tier_rule() -> None:
    print("== tier hysteresis rule")
    T = catalog.Builder._tier
    cases = [  # (cls, rank, days, prev, member) -> tier
        (("share", 40, 1.0, 3, False), (1, 1)), (("share", 60, 1.0, 1, False), (2, 1)),
        (("share", 71, 1.0, 1, False), (2, 2)), (("share", 250, 1.0, 2, False), (3, 2)),
        (("share", 281, 1.0, 2, False), (3, 3)), (("share", 400, 1.0, 1, True), (1, 1)),
        (("share", 300, 1.0, 1, False), (3, 3)), (("bond", 200, 0.95, 3, False), (1, 1)),
        (("bond", 200, 0.8, 1, False), (2, 1)), (("bond", 200, 0.5, 1, False), (2, 2)),
        (("bond", 350, 0.95, 1, False), (2, 1)), (("bond", 1100, 0.2, 2, False), (3, 2)),
        (("bond", 1500, 0.2, 2, False), (3, 3)),
        (("future_asset", 25, 1.0, 1, False), (2, 1)), (("future_asset", 30, 1.0, 1, False), (2, 2)),
    ]
    for (cls, rank, days, prev, member), exp in cases:
        got = T(cls, "X", rank, days, 1.0, prev, member)
        check(got == exp, f"{cls} rank {rank} days {days} prev T{prev} member {member}: {got} == {exp}")


def test_catalog(root: Path) -> None:
    print("== catalog build")
    res = catalog.build(root)
    print("   build:", {k: v for k, v in res.items() if k != "catalog"})
    check(not res["problems"], f"no object errors: {res['problems']}")
    con = catalog.connect(root)
    objs = dict(con.execute("SELECT name, status FROM catalog_objects").fetchall())
    for v in ("ticks", "candles", "history", "listing", "totals", "bars_from_ticks", "quality", "ref_splits",
              "ref_changeover", "ref_futures_series", "ref_dailytable", "ref_cards_description", "ref_cards_boards",
              "index_tickers", "zz_collide", "zz_tables__alpha", "zz_tables__beta", "zz_blocks", "zz_blocks__one",
              "zz_blocks__two", "zz_multi__first", "zz_multi__second"):
        check(objs.get(v) == "ok", f"lake view {v}: {objs.get(v)}")
    check("zz_tables" not in objs and "zz_multi" not in objs, "no union view over tables in plain sub-directories "
                                                               "or files of different schemas")
    r = q1(con, "SELECT count(*), count(x), count(y), min(block), max(block) FROM zz_blocks")
    check(r == (2, 1, 1, "one", "two"), f"zz_blocks: union by name of the block= tables {r}")
    r = q1(con, "SELECT b, engine FROM zz_tables__beta")
    check(r == ("x", "stock"), f"sub-table view keeps its own hive keys {r}")
    for v in ("ticks_ts", "candles_ts", "bars_unified", "history_boards", "instrument_master", "instruments",
              "ticker_identity", "shares_daily_main", "bonds_daily_main", "funds_stitched", "split_events",
              "split_events_inferred", "split_factors", "shares_history_adj", "bars_from_ticks_adj",
              "trading_calendar", "futures_contracts", "futures_roll_calendar", "futures_continuous_daily",
              "liquidity_tiers", "liquidity_tiers_current", "quality_summary", "quality_requeue",
              "calendar_dailytable", "futures_continuous_candles"):
        check(objs.get(v) == "ok", f"object {v}: {objs.get(v)}")
    roles = dict(con.execute("SELECT role, view FROM catalog_roles").fetchall())
    for role, view in (("splits", "ref_splits"), ("changeover", "ref_changeover"),
                       ("futures_series", "ref_futures_series"), ("dailytable", "ref_dailytable"),
                       ("cards_boards", "ref_cards_boards"), ("cards_description", "ref_cards_description"),
                       ("index_tickers", "index_tickers")):
        check(roles.get(role) == view, f"role {role} -> {roles.get(role)}")
    lake = get_paths(root).lake
    # row counts of views = parquet footers
    for view, sub in (("ticks", "ticks"), ("history", "history"), ("candles", "candles"), ("totals", "totals")):
        n_files = sum(pq.read_metadata(f).num_rows for f in (lake / sub).rglob("*.parquet"))
        check(q1(con, f"SELECT count(*) FROM {view}")[0] == n_files, f"{view}: rows = files ({n_files})")
    r = q1(con, "SELECT ticker, v FROM zz_collide ORDER BY v LIMIT 1")
    check(r == ("SI", 1), f"hive key repeating a file column: the file value wins {r}")
    r = q1(con, "SELECT typeof(\"interval\"), typeof(secid), typeof(board) FROM candles LIMIT 1")
    check(r == ("BIGINT", "VARCHAR", "VARCHAR"), f"hive types of candles {r}")
    r = q1(con, "SELECT typeof(year), typeof(market) FROM ticks LIMIT 1")
    check(r == ("BIGINT", "VARCHAR"), f"hive types of ticks {r}")
    # UTC
    for market, d, hours in (("shares", "2005-06-01", 4), ("selt", "2015-06-01", 3), ("options", "2012-03-01", 4),
                             ("bonds", "2004-06-01", 4)):
        r = q1(con, "SELECT min(date_diff('minute', ts_utc, ts_msk)), max(date_diff('minute', ts_utc, ts_msk)), "
                    "count(*) FILTER (WHERE ts_msk IS NULL) FROM ticks_ts WHERE market = ? AND tradedate = ?",
               market, dt.date.fromisoformat(d))
        check(r[0] == r[1] == hours * 60 and r[2] == 0, f"ticks_ts {market} {d}: UTC = MSK - {hours}h {r}")
    r = q1(con, "SELECT min(date_diff('minute', ts_utc, ts_msk)), max(date_diff('minute', ts_utc, ts_msk)) "
                "FROM candles_ts WHERE secid = 'SiU6'")
    check(r == (180, 180), f"candles_ts 2026: UTC = MSK - 3h {r}")
    r = q1(con, "SELECT min(date_diff('minute', ts_utc, ts_msk)) FROM bars_from_ticks_ts WHERE market = 'shares'")
    check(r[0] == 240, f"bars_from_ticks_ts 2005 (summer): -4h {r}")
    # instruments
    r = q1(con, "SELECT asset_class, isin, board_main FROM instrument_master WHERE secid = 'SBER' AND boardid = 'TQBR'")
    check(r == ("share", "RU0009029540", True), f"instrument_master SBER TQBR {r}")
    r = q1(con, "SELECT asset_class, card_is_primary FROM instrument_master WHERE secid = 'TMOS' AND boardid = 'TQBR'")
    check(r is not None and r[0] == "fund", f"instrument_master TMOS is a fund {r}")
    r = q1(con, "SELECT excluded_board FROM instrument_master WHERE boardid = 'SMAL' LIMIT 1")
    check(r == (True,), f"SMAL is an excluded board {r}")
    r = q1(con, "SELECT count(*), count(DISTINCT (engine, market, secid)) FROM instruments")
    check(r[0] == r[1] and r[0] > 2000, f"instruments: one row per secid ({r})")
    r = q1(con, "SELECT current_secid FROM ticker_identity WHERE secid = 'SBER03'")
    check(r == ("SBER",), f"ticker_identity SBER03 -> SBER {r}")
    r = q1(con, "SELECT current_secid, current_secid_with_redom FROM ticker_identity WHERE secid = 'YNDX'")
    check(r is not None and r[1] == "YDEX", f"ticker_identity YNDX -> YDEX via redomiciliation {r}")
    # stitched series
    r = q1(con, "SELECT count(*), count(DISTINCT (secid, tradedate)) FROM shares_daily_main")
    check(r[0] == r[1] and r[0] > 0, f"shares_daily_main unique (secid, tradedate) {r}")
    r = con.execute("SELECT tradedate, main_boardid, after_migration FROM funds_stitched WHERE secid = 'TMOS' "
                    "AND tradedate >= DATE '2026-01-01' ORDER BY tradedate").fetchall()
    check([(str(a), b, c) for a, b, c in r] == [("2026-06-19", "TQTF", False), ("2026-06-22", "TQBR", True)],
          f"funds_stitched TMOS TQTF -> TQBR {r}")
    r = q1(con, "SELECT count(*), count(DISTINCT (secid, tradedate)) FROM bonds_daily_main")
    check(r[0] == r[1] and r[0] > 0, f"bonds_daily_main unique {r}")
    # splits
    r = q1(con, "SELECT \"before\" / \"after\", source FROM split_events WHERE secid = 'GMKN' "
                "AND tradedate = DATE '2024-04-08'")
    check(r is not None and abs(r[0] - 0.01) < 1e-12 and r[1] == "iss", f"GMKN split 1:100 from ISS {r}")
    r = q1(con, "SELECT ratio, in_iss_table FROM split_events_inferred WHERE secid = 'GMKN'")
    check(r is not None and abs(r[0] - 0.01) < 1e-4 and r[1], f"GMKN split inferred from candles/history = ISS {r}")
    r = q1(con, "SELECT count(*) FROM split_events WHERE secid = 'GMKN' AND source = 'candles_ratio'")
    check(r[0] == 0, "inferred GMKN event not duplicated in split_events")
    rows = con.execute("""SELECT h.tradedate, h.close_adj, c.close FROM shares_history_adj h
        JOIN candles c ON c.secid = h.secid AND CAST(c.begin AS DATE) = h.tradedate AND c."interval" = 24
        WHERE h.secid = 'GMKN' AND h.boardid = 'TQBR' AND h.close IS NOT NULL ORDER BY 1""").fetchall()
    check(len(rows) >= 20 and all(abs(a - b) <= 0.0001 * b for _, a, b in rows),
          f"GMKN TQBR close_adj = ISS candle close on {len(rows)} days (before and after the split)")
    # calendar
    r = q1(con, "SELECT count(*) FILTER (WHERE is_trading), count(*) FROM trading_calendar WHERE engine = 'futures' "
                "AND market = 'forts' AND tradedate BETWEEN DATE '2026-05-04' AND DATE '2026-09-25'")
    check(r[0] >= 100 and r[0] == r[1], f"FORTS calendar May-Sep 2026: {r}")
    r = q1(con, "SELECT count(*) FROM trading_calendar WHERE isodow IN (6, 7) AND engine = 'futures'")
    check(r[0] == 0, "FORTS history has no weekend dates (weekend sessions belong to Monday)")
    r = q1(con, "SELECT count(*) FROM calendar_dailytable WHERE engine = 'stock' AND is_work_day = 0")
    check(r[0] > 10, f"dailytable exceptions (stock non-working days) {r}")
    # futures
    r = q1(con, "SELECT asset_key, expiration_date, is_regular, contract_key FROM futures_contracts WHERE secid = 'SiU6'")
    check(r is not None and r[0] == "SI" and r[2] and r[1].month == 9 and r[3].startswith("SIU6@"),
          f"futures_contracts SiU6 {r}")
    test_rolls(con)
    # tiers
    r = q1(con, "SELECT count(*), count(DISTINCT (asset_class, secid, review_date)) FROM liquidity_tiers")
    check(r[0] == r[1] and r[0] > 0, f"liquidity_tiers unique key {r}")
    r = q1(con, "SELECT tier, rank, imoex_member, n_days, window_end FROM liquidity_tiers WHERE secid = 'SBER' "
                "AND review_date = DATE '2026-09-01'")
    check(r is not None and r[0] == 1 and r[4] < dt.date(2026, 9, 1),
          f"SBER T1 at the 2026-09-01 review, window before the review {r}")
    r = q1(con, "SELECT min(tier), max(tier) FROM liquidity_tiers WHERE asset_class = 'bond' AND secid LIKE 'SU%'")
    check(r == (1, 1), f"OFZ always T1 {r}")
    r = q1(con, "SELECT count(*) FROM liquidity_tiers WHERE asset_class = 'fund' AND review_date = DATE '2026-09-01'")
    check(r[0] > 50, f"funds ranked separately ({r[0]})")
    r = q1(con, "SELECT count(*) FROM liquidity_tiers WHERE asset_class = 'future_asset' AND secid = 'SI'")
    check(r[0] >= 3, f"futures tiers by asset (SI) {r}")
    r = q1(con, "SELECT count(*) FROM liquidity_tiers WHERE window_end >= review_date")
    check(r[0] == 0, "PIT: every window ends before its review date")
    # quality views
    r = q1(con, "SELECT count(*) FROM quality_summary")
    check(r[0] > 0, f"quality_summary rows {r}")
    r = q1(con, "SELECT count(*) FROM quality_requeue WHERE dataset = 'history' AND key = 'stock/shares/2024-04'")
    check(r[0] > 0, f"quality_requeue lists the history month {r}")
    # bars_unified
    r = con.execute("SELECT source, is_derived, count(*) FROM bars_unified GROUP BY ALL ORDER BY 1").fetchall()
    check({(a, b) for a, b, _ in r} == {("iss_candles", 0), ("ticks", 1)}, f"bars_unified sources {r}")
    # continuous candles macro
    r = q1(con, "SELECT count(*), count(DISTINCT secid), min(session_date), max(session_date) "
                "FROM futures_continuous_candles(60)")
    check(r[0] > 1000 and r[1] == 2, f"futures_continuous_candles(60): SiU6 then SiZ6 {r}")
    r = q1(con, """SELECT count(*) FROM futures_continuous_candles(60) c JOIN futures_roll_calendar r
                   ON r.asset_key = c.asset_key AND r.tradedate = c.session_date WHERE r.secid <> c.secid""")
    check(r[0] == 0, "continuous candles use the front contract of their session date")
    con.close()


def test_rolls(con) -> None:
    rows = con.execute("SELECT tradedate, prev_tradedate, secid, is_roll, roll_reason, roll_gap, adj_add, "
                       "days_to_expiry FROM futures_roll_calendar WHERE asset_key = 'SI' ORDER BY tradedate").fetchall()
    check(len(rows) >= 100, f"roll calendar Si: {len(rows)} dates")
    fronts = []
    for r in rows:
        if not fronts or fronts[-1] != r[2]:
            fronts.append(r[2])
    check(fronts[:3] == ["SiM6", "SiU6", "SiZ6"], f"front sequence {fronts}")
    rolls = [r for r in rows if r[3]]
    check(len(rolls) == 2 and all(r[4] in ("oi", "calendar") for r in rolls), f"2 rolls: {[r[:5] for r in rolls]}")
    # independent re-computation of the OI rule from history (T-1 data, next contract)
    hist = {}
    for s, d, oi, settle in con.execute("SELECT secid, tradedate, openposition, settleprice FROM history "
                                        "WHERE engine = 'futures' AND secid IN ('SiM6','SiU6','SiZ6','SiH7')").fetchall():
        hist[(s, d)] = (oi, settle)
    exp = dict(con.execute("SELECT secid, expiration_date FROM futures_contracts WHERE asset_key = 'SI'").fetchall())
    for r in rolls:
        d, pd, new = r[0], r[1], r[2]
        old = fronts[fronts.index(new) - 1]
        check(pd is not None and d <= exp[old], f"roll {old}->{new} on {d} not after {old} expiration {exp[old]}")
        if r[4] == "oi":
            check(hist[(new, pd)][0] > hist[(old, pd)][0], f"{d}: OI {new} > OI {old} on T-1 {pd}")
        # continuity: back-adjusted settle of the old contract on T-1 == settle of the new contract on T-1
        prow = [x for x in rows if x[0] == pd][0]
        gap = hist[(new, pd)][1] - hist[(old, pd)][1]
        check(abs(r[5] - gap) < 1e-6, f"roll gap {r[5]} = settle {new} - settle {old} on {pd}")
        check(abs((hist[(old, pd)][1] + prow[6]) - (hist[(new, pd)][1] + r[6])) < 1e-6,
              f"back-adjusted series continuous across the {d} roll")
    # the first 'oi' roll day: the day before it the OI rule did not hold yet
    for r in rolls:
        if r[4] == "oi":
            i = [x[0] for x in rows].index(r[0])
            d1, pd1 = rows[i - 1][0], rows[i - 1][1]
            new = r[2]
            old = rows[i - 1][2]
            if pd1 is not None and (new, pd1) in hist and (old, pd1) in hist:
                check(hist[(new, pd1)][0] <= hist[(old, pd1)][0], f"{r[0]} is the first day of the OI rule")
    r = con.execute("SELECT count(*), count(DISTINCT (asset_key, tradedate)) FROM futures_continuous_daily "
                    "WHERE asset_key = 'SI'").fetchone()
    check(r[0] == r[1] == len(rows), f"futures_continuous_daily: one row per date ({r})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--fetch-only", action="store_true")
    a = ap.parse_args()
    root = Path(a.root)
    if "moex_data" in root.parts and root.drive.upper() == "D:":
        print("refusing to run on the real data root")
        return 2
    asyncio.run(fetch_fixtures(root))
    if a.fetch_only:
        return 0
    for name, fn in (("bars", lambda: test_bars(root)), ("verify", lambda: test_verify(root)),
                     ("stale_split", lambda: test_stale_split(root)), ("tier_rule", test_tier_rule),
                     ("catalog", lambda: test_catalog(root))):
        try:
            fn()
        except Exception as e:
            traceback.print_exc()
            FAILS.append(f"{name}: {type(e).__name__}: {e}")
    print(f"\n{len(FAILS)} failure(s)" + ("" if not FAILS else ":\n  " + "\n  ".join(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
