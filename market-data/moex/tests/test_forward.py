"""Test of the forward-only module (datasets/forward.py + live.py). Plain script: exit code 0 = pass.

    .venv/Scripts/python.exe moex_data/tests/test_forward.py [--root <scratch root>] [--keep] [--only offline,...]

1. offline unit checks (no requests): session/slot/priority helpers, checkpoint merge, reconcile with ticks on
   synthetic files, live dedup / restart priming, the trading-hours calendar logic;
2. plans and runs real tasks on a SCRATCH root (never the real D:\\moex_data): fwd_trades (options: a full served
   session; FORTS: 2 pages; shares: a 2-page checkpoint of the running day), fwd_index_ticks (4 indices),
   fwd_snapshot, fwd_specs, fwd_cbr, fwd_calendar, plus the anonymous `ticks` of the options session -- then checks the
   Parquet against independent sources:
     options trades  TRADENO set == tick history of the same session minus its off-market deals (reconcile_with_ticks)
     IMOEX values    last value of the day == daily history CLOSE
     snapshots       securities rows == marketdata rows, snapshot_ts / dataversion dates present, FORTS spec columns
3. live.py --once twice: board-level order books and L1 written with sane shapes; the second pass is deduplicated
   (fully if every market is closed, else at least partly) and its counters add up.
About 120 requests at <= 2 req/s.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import io
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))

from moexdata import cli, live  # noqa: E402
from moexdata.config import Paths  # noqa: E402
from moexdata.datasets import forward as fw  # noqa: E402
from moexdata.http import Client  # noqa: E402
from moexdata.store import lake_file, read_meta, write_parquet  # noqa: E402

DEFAULT_ROOT = Path(r"<home>\AppData\Local\Temp"
                    r"\agent_tests\forward\root_test")
FAILS: list[str] = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def q(sql: str):
    return duckdb.sql(sql).fetchall()


def glob(root: Path, rel: str) -> str:
    return (root / "lake" / rel).as_posix()


# ── 1. offline ──────────────────────────────────────────────────────────────────────────────────────────────────────
def offline_checks(root: Path):
    print("offline checks")
    T = dt.datetime
    D = dt.date(2026, 9, 25)                 # Friday
    SAT = dt.date(2026, 9, 26)
    check(not fw.finished(D, T(2026, 9, 25, 23, 50)), "clearing session not finished at 23:50")
    check(fw.finished(D, T(2026, 9, 25, 23, 55)), "clearing session finished at 23:55")
    check(not fw.finished(SAT, T(2026, 9, 26, 19, 10)), "clearing kind ignores the weekend close")
    check(fw.finished(SAT, T(2026, 9, 26, 19, 10), "calendar", T(2026, 9, 26, 18, 59, 59)),
          "weekend day finished at 19:10 when the last trade was 18:59:59")
    check(not fw.finished(SAT, T(2026, 9, 26, 19, 10), "calendar", T(2026, 9, 26, 19, 9)),
          "working Saturday (trades at 19:09) is not finished at 19:10")
    check(not fw.finished(SAT, T(2026, 9, 26, 12, 0), "calendar", T(2026, 9, 26, 11, 0)),
          "weekend day not finished at noon")
    check(not fw.finished(D, T(2026, 9, 25, 19, 30), "calendar", T(2026, 9, 25, 19, 0)),
          "weekday not finished before 23:55 (evening session)")
    check(fw._slot(None, T(2026, 9, 27, 0, 29, 50)) == (dt.date(2026, 9, 27), "0030"), "slot rounds to nearest half hour")
    check(fw._slot(None, T(2026, 9, 26, 23, 50)) == (dt.date(2026, 9, 27), "0000"), "23:50 rounds into the next day's 0000")
    check(fw._slot("7:15", T(2026, 9, 27, 3, 0)) == (dt.date(2026, 9, 27), "0715"), "explicit slot HH:MM")
    p_old, p_new = fw._prio(fw.BAND_TRADES, dt.date(2026, 9, 24)), fw._prio(fw.BAND_TRADES, D)
    check(p_old < p_new < -1e9, "perishable: before the daily band (-1e9), older session first")
    check(fw._prio(fw.BAND_INDEX_OTHER, dt.date(2030, 1, 1)) < -1e9, "every forward band precedes the daily job")

    # checkpoint merge: the final misses 2 trades that a checkpoint has; a trade in two checkpoints is added once
    p = Paths(root / "offline").ensure()
    ck = fw.ckpt_dir(p, "forts", dt.date(2026, 9, 28))
    ck.mkdir(parents=True, exist_ok=True)
    mk = lambda recs: pa.table({"tradeno": pa.array([r[0] for r in recs], pa.int64()),
                                "recno": pa.array([r[1] for r in recs], pa.int64()),
                                "trade_session_date": pa.array([dt.date(2026, 9, 28)] * len(recs), pa.date32())})
    write_parquet(ck / "2026-09-26.parquet", mk([(11, 1), (12, 2), (13, 3)]))
    write_parquet(ck / "2026-09-27.parquet", mk([(12, 2), (14, 4)]))
    final = mk([(13, 3), (14, 4), (15, 5)])
    merged, added = fw.merge_checkpoints(final, p, "forts", dt.date(2026, 9, 28), "recno")
    check(added == 2 and merged.column("tradeno").to_pylist() == [11, 12, 13, 14, 15],
          f"checkpoint merge adds only missing trades, sorted by cursor ({added}, {merged.column('tradeno').to_pylist()})")
    same, zero = fw.merge_checkpoints(mk([(11, 1), (12, 2), (13, 3), (14, 4)]), p, "forts", dt.date(2026, 9, 28),
                                      "recno")
    check(zero == 0 and same.num_rows == 4, "checkpoint merge is a no-op when the final has everything")

    # reconcile with ticks: 1 off-market deal missing from the feed is expected, anything else is not
    d = "2026-09-25"
    tick = pa.table({"tradeno": pa.array([1, 2, 3, 4], pa.int64()), "offmarketdeal": pa.array([0, 0, 1, 0], pa.int64())})
    write_parquet(lake_file(p, "ticks", "market=options", "year=2026", name=d), tick)
    write_parquet(lake_file(p, "fwd_trades", "market=options", "year=2026", name=d),
                  pa.table({"tradeno": pa.array([1, 2, 4], pa.int64())}))
    r = fw.reconcile_with_ticks(p, "options", d)
    check(r["ok"] is True and r["offmarket"] == 1 and r["missing"] == 0, f"reconcile ok with 1 off-market deal {r}")
    write_parquet(lake_file(p, "fwd_trades", "market=options", "year=2026", name=d),
                  pa.table({"tradeno": pa.array([1, 4, 9], pa.int64())}))
    r = fw.reconcile_with_ticks(p, "options", d)
    check(r["ok"] is False and r["missing"] == 1 and r["extra"] == 1, f"reconcile detects a gap and an extra {r}")

    # live dedup
    book = pa.table({"secid": ["A", "A", "B", "B"], "buysell": ["B", "S", "B", "S"], "price": [1.0, 2.0, 3.0, 4.0],
                     "seqnum": pa.array([10, 11, 20, 20], pa.int64()), "updatetime": ["10:00:00", "10:00:01",
                                                                                      "10:00:00", "10:00:00"]})
    last: dict = {}
    check(live.dedup_books(book, last).num_rows == 4, "first board book: all rows")
    check(live.dedup_books(book, last).num_rows == 0, "same board book again: nothing")
    book2 = book.set_column(3, "seqnum", pa.array([10, 11, 21, 21], pa.int64()))
    out = live.dedup_books(book2, last)
    check(out.num_rows == 2 and set(out.column("secid").to_pylist()) == {"B"}, "only the changed security's book")
    primed = live.prime_state(live._stamp(book2, T(2026, 9, 26, 12, 0)), "orderbook")
    check(primed == last, f"restart priming reproduces the dedup state {primed}")
    l1 = pa.table({"secid": ["A", "B"], "boardid": ["X", "X"], "seqnum": pa.array([1, 2], pa.int64()),
                   "updatetime": ["10:00:00", "10:00:00"]})
    st: dict = {}
    check(live.dedup_rows(l1, st).num_rows == 2 and live.dedup_rows(l1, st).num_rows == 0, "L1 dedup")
    l1b = l1.set_column(2, "seqnum", pa.array([1, 3], pa.int64()))
    check(live.dedup_rows(l1b, st).column("secid").to_pylist() == ["B"], "L1: only the changed row")

    cal = live.Calendar()
    week = {i: {"week_day": i, "is_work_day": 1, "start_time": "06:20:00", "stop_time": "23:59:59"} for i in range(1, 8)}
    cal.timetable = {"stock": week, "futures": {i: {**week[i], "start_time": "07:00:00"} for i in week},
                     "currency": {i: {**week[i], "is_work_day": int(i <= 5)} for i in week}}
    cal.daily = {"stock": {"2026-09-13": {"date": "2026-09-13", "is_work_day": 0},
                           "2026-11-01": {"date": "2026-11-01", "is_work_day": 1, "start_time": "06:50:00",
                                          "stop_time": "23:59:59"}},
                 "futures": {"2026-09-13": {"date": "2026-09-13", "is_work_day": 0}}}
    cal.schedule = [
        {"type": "weekend_session", "time_from": "2026-09-26 10:00:00", "time_till": "2026-09-26 19:00:00"},
        {"type": "oa_booking", "time_from": "2026-09-26 09:50:00", "time_till": "2026-09-26 09:59:00"},
        {"type": "clearing_session", "time_from": "2026-09-28 23:50:00", "time_till": None}]
    check(cal.is_open("shares", T(2026, 9, 24, 12, 0)), "shares open on a weekday noon")
    check(not cal.is_open("shares", T(2026, 9, 24, 3, 0)), "shares closed at 03:00")
    check(not cal.is_open("shares", T(2026, 9, 24, 23, 55)), "shares closed after 23:51")
    check(cal.is_open("bonds", T(2026, 9, 24, 12, 0)), "bonds open on a weekday")
    check(cal.is_open("shares", T(2026, 9, 26, 12, 0)), "shares weekend session")
    check(not cal.is_open("shares", T(2026, 9, 26, 8, 0)), "no shares before the weekend session")
    check(cal.is_open("bonds", T(2026, 9, 26, 12, 0)), "bonds trade in the weekend session (TQCB 2026-09-26)")
    check(cal.is_open("bonds", T(2026, 11, 1, 20, 0)), "explicit working Saturday: full day")
    check(not cal.is_open("shares", T(2026, 9, 13, 12, 0)), "cancelled weekend session (dailytable)")
    check(cal.is_open("forts", T(2026, 9, 26, 9, 55)), "FORTS weekend auction per session_schedule")
    check(not cal.is_open("forts", T(2026, 9, 26, 19, 30)), "FORTS closed after the weekend session")
    check(cal.is_open("forts", T(2026, 9, 24, 20, 0)), "FORTS evening (timetable fallback)")
    check(not cal.is_open("forts", T(2026, 9, 24, 6, 30)), "FORTS closed before 07:00")
    check(not cal.is_open("selt", T(2026, 9, 26, 12, 0)) and cal.is_open("selt", T(2026, 9, 24, 12, 0)),
          "currency: weekdays only")


# ── 2. datasets ─────────────────────────────────────────────────────────────────────────────────────────────────────
async def index_close(secid: str, d: str) -> float | None:
    async with Client("iss", rate=2) as c:
        doc = await c.get(f"/history/engines/stock/markets/index/securities/{secid}", {"from": d, "till": d})
    cols = doc["history"]["columns"]
    rows = [dict(zip(cols, r)) for r in doc["history"]["data"]]
    return rows[0]["CLOSE"] if rows else None


def cli_run(*argv):
    rc = cli.main(list(argv))
    check(rc == 0, f"cli {' '.join(argv[2:6])} -> {rc}")


def dataset_checks(root: Path):
    R = str(root)
    print("plan")
    cli_run("--root", R, "plan", "fwd_trades", "-o", 'markets=["options"]')
    cli_run("--root", R, "plan", "fwd_trades", "-o", 'markets=["forts"]', "-o", "max_pages=2")
    cli_run("--root", R, "plan", "fwd_trades", "-o", 'markets=["shares"]', "-o", "checkpoint=true",
            "-o", "max_pages=2")
    cli_run("--root", R, "plan", "fwd_index_ticks", "-o", 'secids=["IMOEX","RGBI","RUSFARRT","NOSUCHIDX"]')
    cli_run("--root", R, "plan", "fwd_snapshot", "-o",
            'markets=["stock/shares","stock/bonds","currency/selt","stock/index"]', "-o", "at=0030")
    cli_run("--root", R, "plan", "fwd_specs", "-o", "at=0630")
    cli_run("--root", R, "plan", "fwd_cbr")
    cli_run("--root", R, "plan", "fwd_calendar")
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    tasks = db.execute("SELECT dataset, key, lane, priority FROM tasks ORDER BY priority").fetchall()
    for t in tasks:
        print("   ", t)
    check(all(t[3] < -1e9 for t in tasks), "all forward tasks precede the daily band (priority < -1e9)")
    check({t[2] for t in tasks if t[0] == "fwd_trades"} == {"apim"}, "fwd_trades on lane apim")
    check({t[2] for t in tasks if t[0] != "fwd_trades"} == {"iss"}, "other forward datasets on lane iss")
    idx_dates = sorted(t[1].split("/")[1] for t in tasks if t[0] == "fwd_index_ticks")
    check(len(idx_dates) >= 1, f"index days planned {idx_dates}")
    opt = [t[1] for t in tasks if t[0] == "fwd_trades" and t[1].startswith("options/")]
    check(len(opt) >= 1, f"options session planned {opt}")
    ck = [t[1] for t in tasks if t[0] == "fwd_trades" and "/ckpt-" in t[1]]
    check(len(ck) == 1 and ck[0].startswith("shares/"), f"shares checkpoint of the running day planned {ck}")
    # the anonymous tick history of the same options session (for the exact reconciliation)
    for key in opt:
        d = key.split("/")[1]
        cli_run("--root", R, "plan", "ticks", "-o", 'markets=["options"]', "-o", f"start={d}", "-o", f"end={d}")

    print("run")
    cli_run("--root", R, "run", "--lane", "apim", "--apim-rate", "2", "--workers", "1", "--dataset", "fwd_trades")
    cli_run("--root", R, "run", "--lane", "iss", "--rate", "2", "--workers", "2", "--dataset",
            "fwd_index_ticks,fwd_snapshot,fwd_specs,fwd_cbr,fwd_calendar")
    cli_run("--root", R, "run", "--lane", "ticks", "--rate", "2", "--workers", "1", "--dataset", "ticks")
    st = db.execute("SELECT dataset, key, status, rows, requests, error FROM tasks ORDER BY dataset, key").fetchall()
    for s in st:
        print("   ", s[:5], (s[5] or "")[:200])
    check(all(s[2] == "done" for s in st), "every task done")
    print(f"    task requests: {sum(s[4] or 0 for s in st)}")

    print("fwd_trades / options (full session)")
    for key in opt:
        d = key.split("/")[1]
        f = root / "lake" / "fwd_trades" / "market=options" / f"year={d[:4]}" / f"{d}.parquet"
        check(f.exists(), f"file {f.relative_to(root)}")
        if not f.exists():
            continue
        t = pq.read_table(f)
        meta = read_meta(f)
        print(f"    meta: { {k: meta.get(k) for k in ('session_src', 'pages', 'partial', 'numtrades_marketdata')} }")
        sch = dict(zip(t.schema.names, t.schema.types))
        check(sch.get("tradeno") == pa.int64() and sch.get("recno") == pa.int64()
              and sch.get("openposition") == pa.int64(), "types: tradeno/recno/openposition int64")
        check(sch.get("systime") == pa.timestamp("ms") and sch.get("trade_session_date") == pa.date32(),
              "types: systime timestamp[ms], trade_session_date date32")
        tn = t.column("tradeno").to_pylist()
        check(len(set(tn)) == len(tn), f"{len(tn)} trades, TRADENO unique")
        check(set(t.column("trade_session_date").to_pylist()) == {dt.date.fromisoformat(d)}, "one trade session")
        check(set(t.column("buysell").to_pylist()) <= {"B", "S"} and t.column("buysell").null_count == 0,
              "BUYSELL (aggressor) filled with B/S")
        rec = t.column("recno").to_pylist()
        check(all(a < b for a, b in zip(rec, rec[1:])), "RECNO strictly increasing")
        if meta.get("numtrades_marketdata") is not None:
            short = meta["numtrades_marketdata"] - t.num_rows
            check(0 <= short <= max(50, 0.01 * t.num_rows), f"rows vs Σ NUMTRADES: short by {short} (off-market)")
        r = fw.reconcile_with_ticks(Paths(root), "options", d)
        print(f"    reconcile: {r}")
        check(r["ok"] is True, f"{d}: feed == tick history minus {r.get('offmarket')} off-market deals "
                               f"(missing {r.get('missing')}, extra {r.get('extra')})")
        check(r.get("offmarket_in_fwd") == 0, "no off-market deal in the feed")

    print("fwd_trades / forts (2 pages of the previous session)")
    ff = sorted((root / "lake" / "fwd_trades" / "market=forts").glob("year=*/*.parquet"))
    check(len(ff) >= 1, "forts file written")
    for f in ff:
        t, meta = pq.read_table(f), read_meta(f)
        check(t.num_rows == 10000 and meta.get("partial") is True, f"{f.name}: 2 full pages, flagged partial")
        rec = t.column("recno").to_pylist()
        check(all(a < b for a, b in zip(rec, rec[1:])) and len(set(t.column("tradeno").to_pylist())) == 10000,
              "RECNO increasing across pages, TRADENO unique")
        check(t.column("openposition").null_count == 0 and set(t.column("buysell").to_pylist()) <= {"B", "S"},
              "OPENPOSITION and BUYSELL present")

    print("fwd_trades / shares checkpoint (tradeno cursor)")
    cf = sorted((root / "lake" / "fwd_trades_ckpt" / "market=shares").glob("session=*/*.parquet"))
    check(len(cf) == 1, f"checkpoint file {[str(x.relative_to(root)) for x in cf]}")
    for f in cf:
        t, meta = pq.read_table(f), read_meta(f)
        tn = t.column("tradeno").to_pylist()
        day = dt.date.fromisoformat(f.parent.name.split("=")[1])
        check(t.num_rows == 10000 and meta.get("partial") is True, f"{t.num_rows} rows, flagged partial")
        check(all(a < b for a, b in zip(tn, tn[1:])), "TRADENO strictly increasing across pages (next_trade=1)")
        check(set(t.column("tradedate").to_pylist()) == {day}, f"every trade of day {day}")
        check({"buysell", "systime", "tradingsession", "boardid"} <= set(t.column_names),
              "BUYSELL, SYSTIME, TRADINGSESSION present")

    print("fwd_index_ticks")
    files = sorted((root / "lake" / "fwd_index_ticks").glob("group=*/year=*/*.parquet"))
    check(len(files) == len(idx_dates), f"{len(files)} index files for {len(idx_dates)} days")
    for f in files:
        d = f.stem
        meta = read_meta(f)
        rs = q(f"SELECT secid, count(*), count(DISTINCT tradeno), min(tradedate), max(tradedate), "
               f"arg_max(price, tradeno), min(tradetime), max(tradetime) FROM read_parquet('{f.as_posix()}') "
               f"GROUP BY 1 ORDER BY 1")
        print(f"    {d}: {rs}; skipped {meta.get('skipped')}; src {meta.get('session_src')}")
        by = {r[0]: r for r in rs}
        check("IMOEX" in by and by["IMOEX"][1] > 20000, f"{d}: IMOEX ~1/s values ({by.get('IMOEX', [0, 0])[1]})")
        check(all(r[1] == r[2] for r in rs), f"{d}: TRADENO unique per index")
        check(all(str(r[3]) == d == str(r[4]) for r in rs), f"{d}: every value of day {d}")
        check("NOSUCHIDX" in (meta.get("skipped") or {}), f"{d}: unknown index skipped, not fatal")
        if "IMOEX" in by:
            close = asyncio.run(index_close("IMOEX", d))
            check(close is not None and abs(by["IMOEX"][5] - close) < 0.011,
                  f"{d}: last IMOEX value {by['IMOEX'][5]} == history CLOSE {close}")

    print("fwd_snapshot / fwd_specs")
    for mk in ["stock/shares", "stock/bonds", "currency/selt", "stock/index", "futures/forts", "futures/options"]:
        e, m = mk.split("/")
        base = root / "lake" / "fwd_snapshot"
        sec = sorted(base.glob(f"block=securities/engine={e}/market={m}/year=*/*.parquet"))
        md = sorted(base.glob(f"block=marketdata/engine={e}/market={m}/year=*/*.parquet"))
        check(len(sec) == 1 and len(md) == 1, f"{mk}: securities + marketdata files {[p.name for p in sec]}")
        if sec and md:
            ts, tm = pq.read_table(sec[0]), pq.read_table(md[0])
            check(ts.num_rows > 0 and ts.num_rows == tm.num_rows, f"{mk}: {ts.num_rows} securities == marketdata rows")
            check(ts.column("snapshot_ts").null_count == 0 and ts.schema.field("snapshot_ts").type == pa.timestamp("ms"),
                  f"{mk}: snapshot_ts filled")
            check(ts.column("snapshot_session_date").null_count == 0 and ts.column("snapshot_trade_date").null_count
                  == 0, f"{mk}: snapshot_trade_date / snapshot_session_date (dataversion)")
            keys_s = set(zip(ts.column("secid").to_pylist(), ts.column("boardid").to_pylist()))
            keys_m = set(zip(tm.column("secid").to_pylist(), tm.column("boardid").to_pylist()))
            check(keys_s == keys_m and len(keys_s) == ts.num_rows, f"{mk}: (secid, boardid) unique, same in both")
    y = sorted((root / "lake" / "fwd_snapshot").glob("block=marketdata_yields/engine=stock/market=bonds/*/*.parquet"))
    check(len(y) == 1 and pq.read_table(y[0]).num_rows > 1000, "bonds marketdata_yields snapshot")
    fs = sorted((root / "lake" / "fwd_snapshot").glob("block=securities/engine=futures/market=forts/*/*T0630.parquet"))
    check(len(fs) == 1, "fwd_specs slot 0630 file")
    if fs:
        t = pq.read_table(fs[0])
        check({"initialmargin", "stepprice", "minstep", "highlimit", "lowlimit", "buysellfee"} <= set(t.column_names),
              "FORTS specs columns (margin, step price, limits, fees)")

    print("fwd_cbr / fwd_calendar")
    cb = sorted((root / "lake" / "fwd_cbr").glob("block=cbrf/*/*.parquet"))
    check(len(cb) == 1 and pq.read_table(cb[0]).column("cbrf_usd_last").to_pylist()[0] > 0, "CBR USD rate")
    for b in ("wap_rates", "auctions", "fixed"):
        check(len(list((root / "lake" / "fwd_cbr").glob(f"block={b}/*/*.parquet"))) == 1, f"cbr block {b}")
    for e in fw.CAL_ENGINES:
        tt = sorted((root / "lake" / "fwd_calendar").glob(f"block=timetable/engine={e}/*/*.parquet"))
        dl = sorted((root / "lake" / "fwd_calendar").glob(f"block=dailytable/engine={e}/*/*.parquet"))
        check(len(tt) == 1 and pq.read_table(tt[0]).num_rows == 7, f"{e}: timetable 7 week days")
        check(len(dl) == 1 and pq.read_table(dl[0]).num_rows >= 50, f"{e}: dailytable exceptions")
    check(len(list((root / "lake" / "fwd_calendar").glob("block=session_schedule/engine=futures/*/*.parquet"))) == 1,
          "futures session_schedule")
    stl = list((root / "lake" / "fwd_calendar").glob("block=settlements_*/engine=stock/*/*.parquet"))
    check(len(stl) >= 1, f"settlement calendar {[p.parent.parent.parent.name for p in stl]}")

    print("idempotency")
    before = pq.read_table(cb[0]).num_rows if cb else -1
    cli_run("--root", R, "requeue", "fwd_cbr")
    cli_run("--root", R, "run", "--lane", "iss", "--rate", "2", "--workers", "1", "--dataset", "fwd_cbr")
    cb2 = sorted((root / "lake" / "fwd_cbr").glob("block=cbrf/*/*.parquet"))
    check(cb2 == cb and pq.read_table(cb2[0]).num_rows == before, "rerun rewrites the same file, same rows")
    db.close()


# ── 3. live ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def live_once(root: Path) -> dict:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = live.main(["--root", str(root), "--once"])
    check(rc == 0, "live --once exit 0")
    return json.loads(buf.getvalue().strip().splitlines()[-1])


def live_checks(root: Path):
    print("live --once")
    cal = live.Calendar()

    async def _load():
        async with Client("iss", rate=2) as c:
            await cal.refresh(c)
    asyncio.run(_load())
    open_now = {m: cal.is_open(m) for m in ("shares", "bonds", "forts", "selt")}
    print(f"    open now: {open_now}")
    r1 = live_once(root)
    print("   ", {k: v for k, v in r1.items() if k != "universe"})
    u = r1["universe"]
    check(len(u["shares"]) == 10 and len(u["futures"]) == 10, "universe: 10 shares, 10 futures")
    check(len({f["asset"] for f in u["futures"]}) == 10, "one front contract per FORTS asset")
    check(r1["errors"] == len(r1["disabled"]) and r1["http_requests"] <= 30,
          f"errors only from refused boards {r1['disabled']}, {r1['http_requests']} requests")
    ob = glob(root, "live/orderbook/**/*.parquet")
    rs = q(f"SELECT board, count(DISTINCT secid), max(n), count(DISTINCT snapshot_ts) FROM "
           f"(SELECT board, secid, snapshot_ts, count(*) n FROM read_parquet('{ob}', hive_partitioning=true) "
           f"GROUP BY ALL) GROUP BY 1 ORDER BY 1")
    print(f"    books per board (secids, max rows per book, snapshots): {rs}")
    by = {r[0]: r for r in rs}
    check("RFUD" in by and by["RFUD"][1] > 100 and by["RFUD"][2] <= 40, "RFUD: >100 futures books, <= 20x20 levels")
    check("TQBR" in by and by["TQBR"][1] > 100 and by["TQBR"][2] <= 20, "TQBR: >100 share books, <= 10x10 levels")
    check(all(r[3] == 1 for r in rs), "one snapshot per board in a single pass")
    top = set(u["shares"]) | {f["secid"] for f in u["futures"]}
    got = {r[0] for r in q(f"SELECT DISTINCT secid FROM read_parquet('{ob}')")}
    check(top <= got, f"the board books cover the top-10 shares and futures (missing {sorted(top - got)})")
    md = glob(root, "live/marketdata/**/*.parquet")
    rs = q(f"SELECT board, count(*), count(DISTINCT (secid, boardid)) FROM read_parquet('{md}', hive_partitioning=true)"
           f" GROUP BY 1 ORDER BY 1")
    print(f"    L1 rows per board: {rs}")
    by = {r[0]: r for r in rs}
    check(by.get("RFUD", (0, 0))[1] > 100 and by.get("TQBR", (0, 0))[1] > 100, "L1 rows for RFUD and TQBR")
    check(by.get("ROPD", (0, 0))[1] > 10000, "options board L1 (ROPD)")
    check(all(r[1] == r[2] for r in rs), "one L1 row per security in a single pass")
    n1 = q(f"SELECT count(*) FROM read_parquet('{md}')")[0][0] + q(f"SELECT count(*) FROM read_parquet('{ob}')")[0][0]
    r2 = live_once(root)
    print("   ", {k: v for k, v in r2.items() if k != "universe"})
    n2 = q(f"SELECT count(*) FROM read_parquet('{md}')")[0][0] + q(f"SELECT count(*) FROM read_parquet('{ob}')")[0][0]
    check(r2["dedup"] + r2["snapshots"] + r2["empty"] + r2["errors"] == r2["requests"], "second pass counters add up")
    check(n2 - n1 == r2["rows"], f"rows appended to the same hour files ({n1} -> {n2})")
    if not any(open_now.values()):
        check(r2["rows"] == 0, "markets closed: second pass fully deduplicated")
    else:
        check(r2["rows"] < r1["rows"], f"market open: second pass stores only changes ({r2['rows']} < {r1['rows']})")
    rs = q(f"SELECT count(*), count(DISTINCT (secid, snapshot_ts)) FROM "
           f"(SELECT DISTINCT secid, snapshot_ts, seqnum FROM read_parquet('{ob}'))")
    check(rs[0][0] == rs[0][1], "one SEQNUM per security book snapshot")
    check(not (root / "state" / "live.lock").exists(), "lock released")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--keep", action="store_true", help="do not wipe the scratch root first")
    ap.add_argument("--only", default="offline,datasets,live")
    a = ap.parse_args()
    root = Path(a.root)
    if "moex_data" in root.parts and root.drive.upper().startswith("D"):
        raise SystemExit("refusing to test on the real root")
    if root.exists() and not a.keep:
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    only = a.only.split(",")
    if "offline" in only:
        offline_checks(root)
    if "datasets" in only:
        dataset_checks(root)
    if "live" in only:
        live_checks(root)
    print(f"\n{'PASS' if not FAILS else 'FAIL'}: {len(FAILS)} failed checks")
    for f in FAILS:
        print("  -", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
