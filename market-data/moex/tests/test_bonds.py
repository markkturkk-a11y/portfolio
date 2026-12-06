"""Live test of moexdata/datasets/bonds.py (B3-B6): plans and runs a few real tasks on a scratch root and checks the
written Parquet against cursors / other endpoints. Plain script: exit code 0 = pass. ~270 requests at 2 req/s.

    .venv/Scripts/python.exe moex_data/tests/test_bonds.py
Roots: env MOEX_TEST_ROOT (main sample), MOEX_REVIEW_ROOT, MOEX_REVIEW2_ROOT and MOEX_REVIEW3_ROOT (three
extra samples: other dates / instruments, edge cases, idempotent re-runs), defaults: scratch folders under
agent_tests below (each wiped before its part). Never the real data root. BONDS_TEST_PARTS=main,review,review2,review3 (default:
all) picks the live parts; the offline checks always run. Lanes run through drain(): the runner exits whenever a
package .py changes (so editing the package while the test runs is safe).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from moexdata.blocks import block_table, cursor
from moexdata.config import paths as get_paths
from moexdata.datasets import REGISTRY, Ctx
from moexdata.datasets import bonds
from moexdata.datasets.bonds import BZ_PATH, G_COLS, gcurve_yield
from moexdata.http import Client
from moexdata.runner import run_lane, setup_logging
from moexdata.state import State
from moexdata.store import read_meta

DEFAULT_ROOT = (r"<home>\AppData\Local\Temp"
                r"\agent_tests\bonds\root")
ROOT = Path(os.environ.get("MOEX_TEST_ROOT", DEFAULT_ROOT)).resolve()
REVIEW_ROOT = Path(os.environ.get("MOEX_REVIEW_ROOT", DEFAULT_ROOT.replace(r"\bonds\root",
                                                                           r"\review-bonds\root"))).resolve()
REVIEW2_ROOT = Path(os.environ.get("MOEX_REVIEW2_ROOT", DEFAULT_ROOT.replace(r"\bonds\root",
                                                                             r"\review-bonds\root2"))).resolve()
REVIEW3_ROOT = Path(os.environ.get("MOEX_REVIEW3_ROOT", DEFAULT_ROOT.replace(r"\bonds\root",
                                                                             r"\review-bonds\root3"))).resolve()
for _r in (ROOT, REVIEW_ROOT, REVIEW2_ROOT, REVIEW3_ROOT):
    if str(_r).lower().startswith("d:\\moex_data"):
        sys.exit("refusing to run the test on the real data root")
# live parts to run (the offline checks always run): main sample, and the three extra samples
PARTS = set(os.environ.get("BONDS_TEST_PARTS", "main,review,review2,review3").split(","))

DATASETS = ["listing", "bondization", "zcyc", "zcyc_intraday", "monthendaccints", "bond_yields"]
FAIL: list[str] = []
REQ = {"plan": 0, "check": 0}


def check(cond, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAIL.append(msg)


def read(path: Path) -> pa.Table:
    return pq.read_table(path)


async def drain(root: Path, datasets: list[str], rounds: int = 20) -> None:
    """run_lane until the datasets' pending tasks are done. The runner exits early (counters['reload']) whenever any
    .py file of the package changes on disk -- the package may be edited while this test runs."""
    for _ in range(rounds):
        c = await run_lane("iss", rate=2, workers=2, datasets=datasets, root=str(root))
        st = State(get_paths(root).state / "tasks.sqlite")
        pending = st.db.execute(f"SELECT count(*) FROM tasks WHERE status='pending' AND dataset IN "
                                f"({','.join('?' * len(datasets))})", datasets).fetchone()[0]
        st.close()
        if not c.get("reload") or not pending:
            return
        print(f"  (lane exited for a code reload with {pending} pending task(s): running it again)")


async def plan(ds: str, root: Path | None = None, **opts) -> list:
    p = get_paths(root or ROOT)
    st = State(p.state / "tasks.sqlite")
    async with Client("iss", rate=2) as c:
        ctx = Ctx(p, st, {"iss": c})
        tasks = await REGISTRY[ds].plan(ctx, **opts)
        st.add(tasks)
        REQ["plan"] += ctx.requests
        for e in ctx.extra.get("plan_errors", []):
            print("  plan note:", e)
    st.close()
    print(f"plan {ds} {opts}: {len(tasks)} tasks")
    return tasks


async def offline(p) -> None:
    """Planner / validator logic without requests."""
    print("== offline")
    st = State(p.state / "offline.sqlite")
    ctx = Ctx(p, st, {})
    full = await REGISTRY["bondization"].plan(ctx, snapshot="2026-09-26")
    w = [(t.p["lo"], t.p["hi"]) for t in full]
    check(len(full) == 52 and len({t.key for t in full}) == 52, "bondization: 52 windows, unique keys")
    check((None, "1999-12-31") in w and ("2050-01-01", None) in w, "bondization: open head (till 1999) and tail")
    years = sorted(int(t.p["window"]) for t in full if t.p["window"].isdigit())
    check(years == list(range(2000, 2050)), "bondization: yearly windows 2000..2049 without gaps")
    check(min(full, key=lambda t: t.priority).p["window"] == "2026", "bondization: current year first")
    rec = await REGISTRY["bondization"].plan(ctx, mode="recent", snapshot="2026-09-26")
    check(len(rec) == 1 and rec[0].p["lo"] == "2026-09-19" and rec[0].p["hi"] == "2027-10-31",
          f"bondization recent: one window D-7..D+400 ({rec[0].p['lo']}..{rec[0].p['hi']})")
    check(bonds._refresh_months(dt.date(2026, 10, 2), 3) == ["2026-10", "2026-09"], "refresh months crosses a month")
    check(bonds._refresh_days(dt.date(2026, 10, 2), 2) == ["2026-10-02", "2026-10-01", "2026-09-30"], "refresh days")
    zc = await REGISTRY["zcyc"].plan(ctx, start="2013-05-01", end="2014-02-10")
    check([t.key for t in zc] == ["2014-02", "2014-01"] and zc[1].p["lo"] == "2014-01-06",
          "zcyc: months newest first, clipped at 2014-01-06")
    yl = await REGISTRY["bond_yields"].plan(ctx, start="2017-12-24", end="2017-12-26")
    check([t.key for t in yl] == ["2017-12-26", "2017-12-25", "2017-12-24"]
          and yl[0].priority < yl[2].priority and yl[0].priority > 2e9, "bond_yields: daily, newest first, phase 2")
    # soft-issue detectors
    prm = {"tradedate": [dt.date(2026, 9, 25)] * 2, "tradetime": ["18:54:58", "18:54:59"],
           **{k: [1.0, 2.0] for k in G_COLS}}
    t = pa.table(prm)
    eod = pa.table({"tradedate": [dt.date(2026, 9, 25)], "tradetime": ["18:54:59"], **{k: [2.0] for k in G_COLS}})
    check(bonds.ZcycIntraday._issues(t, eod) == [], "intraday: last row == EOD -> no issue")
    check(bonds.ZcycIntraday._issues(t.slice(0, 1), eod) != [], "intraday: truncated day -> issue")
    check(bonds.ZcycIntraday._issues(t.slice(0, 0), eod) != [], "intraday: empty with EOD -> issue")
    y = pa.table({"secid": ["A", "A", "B"], "boardid": ["X", "X", "X"]})
    check(len(bonds.BondYields._issues(y, 3)) == 1 and len(bonds.BondYields._issues(y.slice(0, 2), 3)) == 2,
          "bond_yields: duplicate keys and count vs TOTAL detected")
    d = dt.date(2026, 9, 25)
    y = pa.table({"tradedate": [d, d, dt.date(2026, 9, 24)], "secid": ["A", "B", "C"], "boardid": ["X"] * 3})
    check(bonds.BondYields._issues(y, 3, d) == ["rows of other dates [datetime.date(2026, 9, 24)]"],
          "bond_yields: foreign date is a soft issue")
    check(bonds._only_date(y, "tradedate", d).num_rows == 2, "_only_date drops foreign-date rows")
    check(bonds.ZcycIntraday._issues(t, eod, dt.date(2026, 9, 24)) != [], "intraday: foreign date -> issue")
    # zcyc EOD day validator: a maxdates row without a curve (2022-02-28 ... 03-18, market closed) is NOT an issue
    e = lambda: pa.table({"tradedate": pa.array([], pa.date32())})                            # noqa: E731
    one = lambda **k: pa.table({"tradedate": [d], **{a: [v] for a, v in k.items()}})           # noqa: E731
    closed = {"params": e(), "yearyields": e(), "securities": e(), "maxdates": one(months=272)}
    check(bonds.Zcyc._day_issues(closed, d) == [], "zcyc: maxdates without params (closure day) is normal")
    part = {**closed, "yearyields": one(period=1.0)}
    check(bonds.Zcyc._day_issues(part, d) != [], "zcyc: yearyields without params -> issue")
    part = {**closed, "params": one(b1=1.0)}
    check(bonds.Zcyc._day_issues(part, d) != [], "zcyc: params without yearyields -> issue")
    check(bonds.Zcyc._day_issues(closed, dt.date(2026, 9, 24)) != [], "zcyc: foreign date -> issue")
    st.close()
    await offline_bz_lenient()


def _bz_doc(start: int, total: int, n: int, outside: int = 0) -> dict:
    """A synthetic market-wide bondization page: `n` coupon rows (the first `outside` dated 1990), empty other blocks."""
    cur = {"columns": ["INDEX", "TOTAL", "PAGESIZE"], "data": [[start, total, 100]]}
    meta = {"isin": {"type": "string"}, "secid": {"type": "string"}, "coupondate": {"type": "date"},
            "value": {"type": "double"}}
    rows_ = [[f"RU{start + i:010d}", f"S{start + i}", "1990-01-01" if i < outside else "2001-06-01", 1.0]
             for i in range(n)]
    doc = {"coupons": {"columns": list(meta), "data": rows_, "metadata": meta}, "coupons.cursor": cur}
    for b in ("amortizations", "offers"):
        doc[b] = {"columns": ["isin", "secid"], "data": [], "metadata": {}}
        doc[f"{b}.cursor"] = {"columns": ["INDEX", "TOTAL", "PAGESIZE"], "data": [[start, 0, 100]]}
    return doc


class FakeCtx(Ctx):
    """Serves pages from ctx.extra['pages'] keyed by `start` -- no network."""

    async def get(self, host, path, params=None):
        self.requests += 1
        return self.extra["pages"][int(params["start"])]


async def offline_bz_lenient() -> None:
    """Paged bondization: strict on the first attempts, stable defects accepted with notes from LENIENT_ATTEMPT."""
    print("== offline bondization strict / lenient (synthetic pages)")
    p = get_paths(ROOT / "offline")
    st = State(p.state / "tasks.sqlite")
    ds = REGISTRY["bondization"]
    task = ds.task("full/1999-01-01/2001", 0, scope="full", snapshot="1999-01-01", window="2001",
                                 lo="2001-01-01", hi="2001-12-31")
    f = p.lake / "bondization" / "block=coupons" / "scope=full" / "snapshot=1999-01-01" / "2001.parquet"
    # clean: 100 + 50 rows of TOTAL 150
    ctx = FakeCtx(p, st, {}, extra={"pages": {0: _bz_doc(0, 150, 100), 100: _bz_doc(100, 150, 50)}})
    task.attempts = 1
    n = await ds.run(ctx, task)
    check(n == 150 and pq.read_table(f).num_rows == 150 and "note" not in ctx.extra,
          f"bz clean: 150 rows, 2 pages, no notes (requests {ctx.requests})")
    # defect: page 2 stays one row short and one row of page 1 is outside the window
    pages = {0: _bz_doc(0, 150, 100, outside=1), 100: _bz_doc(100, 150, 49)}
    ctx = FakeCtx(p, st, {}, extra={"pages": pages})
    task.attempts = 1
    try:
        await ds.run(ctx, task)
        check(False, "bz defect, attempt 1: IncompleteData expected")
    except bonds.IncompleteData as e:
        check("rows (got, want)" in str(e), f"bz defect, attempt 1: strict -> IncompleteData ({str(e)[-60:]})")
    ctx = FakeCtx(p, st, {}, extra={"pages": pages})
    task.attempts = bonds.LENIENT_ATTEMPT
    n = await ds.run(ctx, task)
    notes = st.kv_get(f"notes/bondization/{task.key}", [])
    check(n == 148 and pq.read_table(f).num_rows == 148, f"bz defect, attempt {task.attempts}: 148 rows kept ({n})")
    check(len(notes) == 3 and any("outside the window" in x for x in notes)
          and any("!= TOTAL 150" in x for x in notes), f"bz defect: 3 notes recorded ({notes})")
    check(min(pq.read_table(f).column("coupondate").to_pylist()) >= dt.date(2001, 1, 1),
          "bz defect: the out-of-window row was dropped")
    st.close()
    await offline_review()


class RouteCtx(Ctx):
    """Serves documents from ctx.extra['route'](path, params, call_no) -- no network."""

    async def get(self, host, path, params=None):
        self.requests += 1
        return self.extra["route"](path, params or {}, self.requests)


def _blk(types: dict, data: list[list]) -> dict:
    return {"columns": list(types), "data": data, "metadata": {c: {"type": t} for c, t in types.items()}}


def _cur(total: int) -> dict:
    return {"columns": ["INDEX", "TOTAL", "PAGESIZE"], "data": [[0, total, total]]}


async def offline_review() -> None:
    """Reviewer's fixes, without network: plan caps, stale notes, empty answers confirmed by a second read,
    per-security cross-check of both paths."""
    print("== offline review fixes")
    p = get_paths(ROOT / "offline_review")
    st = State(p.state / "tasks.sqlite")
    ctx = Ctx(p, st, {})
    yday = bonds._yesterday()
    future = (yday + dt.timedelta(days=45)).isoformat()
    # 1. by-date sets never plan today or the future (today's EOD curve / history are not final)
    zc = await REGISTRY["zcyc"].plan(ctx, start=(yday - dt.timedelta(days=3)).isoformat(), end=future)
    check(max(t.key for t in zc) == f"{yday.year:04d}-{yday.month:02d}", f"zcyc plan capped at yesterday's month "
                                                                         f"({[t.key for t in zc]})")
    for ds in ("zcyc_intraday", "bond_yields"):
        ts = await REGISTRY[ds].plan(ctx, start=(yday - dt.timedelta(days=2)).isoformat(), end=future)
        check(max(t.p["date"] for t in ts) == yday.isoformat() and len(ts) == 3, f"{ds} plan capped at yesterday")
    today = yday + dt.timedelta(days=1)
    asked: list = []
    rctx = RouteCtx(p, st, {}, extra={"route": lambda path, q, n: asked.append(q.get("date")) or {}})
    ztoday = REGISTRY["zcyc"].task("today", 0, year=today.year, month=today.month, lo=today.isoformat(), end=None)
    ztoday.attempts = 1
    try:
        await REGISTRY["zcyc"].run(rctx, ztoday)
    except Exception as e:                                   # the old code asked for today and got a damaged doc
        asked.append(type(e).__name__)
    check(asked == [], f"zcyc run never reads today (not final): requested {asked}")
    # 2. a clean re-run removes the kv note of an earlier run
    t0 = REGISTRY["zcyc"].task("1999-01", 0)
    bonds._note(ctx, t0, ["x"])
    had = st.kv_get("notes/zcyc/1999-01") == ["x"]
    bonds._note(ctx, t0, [])
    check(had and st.kv_get("notes/zcyc/1999-01") is None, "clean re-run deletes the stale kv note")

    # 3. zcyc: a weekday answered with empty blocks is read again; data on the second read is kept
    d = dt.date(2026, 9, 24)                                                                 # Thursday
    prm = {"b1": 1579.381757, "b2": -441.54878, "b3": -327.204328, "t1": 0.545248, **{f"g{i}": 0.0 for i in range(1, 10)}}
    periods = [0.25, 0.5, 0.75, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 15.0, 20.0]    # the 11-term grid

    def zdoc(full: bool) -> dict:
        ds_, tt = d.isoformat(), "18:54:59"
        return {"params": _blk({"tradedate": "date", "tradetime": "time", **{k: "double" for k in prm}},
                               [[ds_, tt, *prm.values()]] if full else []),
                "yearyields": _blk({"tradedate": "date", "tradetime": "time", "period": "double", "value": "double"},
                                   [[ds_, tt, x, bonds.gcurve_yield(prm, x)] for x in periods] if full else []),
                "securities": _blk({"tradedate": "date", "secid": "string"}, [[ds_, "SU26238RMFS4"]] if full else []),
                "maxdates": _blk({"tradedate": "date", "maxdate": "date", "months": "int32"},
                                 [[ds_, "2044-07-20", 272]] if full else [])}
    task = REGISTRY["zcyc"].task("2026-09", 0, year=2026, month=9, lo=d.isoformat(), end=d.isoformat())
    task.attempts = 1
    rctx = RouteCtx(p, st, {}, extra={"route": lambda path, q, n: zdoc(full=n > 1)})
    rows_ = await REGISTRY["zcyc"].run(rctx, task)
    f = p.lake / "zcyc" / "block=params" / "year=2026" / "2026-09.parquet"
    check(rows_ == 14 and rctx.requests == 2 and pq.read_table(f).num_rows == 1,
          f"zcyc: weekday false empty -> second read kept ({rows_} rows, {rctx.requests} requests)")
    check(any("empty answer on the first read" in x for x in st.kv_get("notes/zcyc/2026-09", [])),
          "zcyc: false empty recorded in notes")
    rctx = RouteCtx(p, st, {}, extra={"route": lambda path, q, n: zdoc(full=False)})
    rows_ = await REGISTRY["zcyc"].run(rctx, task)
    check(rows_ == 0 and rctx.requests == 2 and not f.exists() and st.kv_get("notes/zcyc/2026-09") is None,
          "zcyc: weekday holiday (empty twice) -> no file, stale file and note removed")

    # 4. bond_yields: history TOTAL 0 is confirmed by an empty yields page; a false 0 is caught
    ydoc = lambda n: {"history_yields": _blk({"tradedate": "date", "secid": "string", "boardid": "string"},  # noqa
                                             [[d.isoformat(), f"S{i}", "TQCB"] for i in range(n)])}
    totals = []

    def yroute(path, q, n):
        if path == bonds.H_PATH:
            return {"history.cursor": _cur(totals.pop(0))}
        return ydoc(rows_in_day if int(q.get("start", 0)) == 0 else 0)
    ytask = REGISTRY["bond_yields"].task(d.isoformat(), 0, date=d.isoformat())
    ytask.attempts = 1
    yf = p.lake / "bond_yields" / "year=2026" / f"{d.isoformat()}.parquet"
    yf.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"x": [1]}), yf)                                          # stale file of an earlier run
    totals[:], rows_in_day = [0], 0
    rctx = RouteCtx(p, st, {}, extra={"route": yroute})
    n = await REGISTRY["bond_yields"].run(rctx, ytask)
    check(n == 0 and rctx.requests == 2 and not yf.exists(),
          f"bond_yields: TOTAL 0 + empty yields page -> done, 2 requests, stale file removed ({rctx.requests})")
    totals[:], rows_in_day = [0, 3], 3                                   # false TOTAL 0, then the real one
    rctx = RouteCtx(p, st, {}, extra={"route": yroute})
    try:
        await REGISTRY["bond_yields"].run(rctx, ytask)
        check(False, "bond_yields: false TOTAL 0 must raise IncompleteData")
    except bonds.IncompleteData as e:
        check("second fetch differs" in str(e), "bond_yields: false TOTAL 0 with yields rows -> IncompleteData")

    # 5. bondization window: all TOTALs 0 on the first read -> confirmed by a second read (here: data appears)
    pages = [_bz_doc(0, 0, 0), _bz_doc(0, 150, 100), _bz_doc(100, 150, 50)]
    rctx = RouteCtx(p, st, {}, extra={"route": lambda path, q, n: pages[n - 1]})
    btask = REGISTRY["bondization"].task("full/1999-01-01/2001", 0, scope="full", snapshot="1999-01-01",
                                         window="2001", lo="2001-01-01", hi="2001-12-31")
    btask.attempts = 1
    n = await REGISTRY["bondization"].run(rctx, btask)
    check(n == 150 and rctx.requests == 3, f"bondization: empty window re-read, data of the 2nd read kept ({n})")

    # 6. bondization_sec: both paths read; offers (no cursor on the statistics path) taken from the fuller path
    cp = {"isin": "string", "secid": "string", "coupondate": "date", "value": "double"}
    am = {"isin": "string", "secid": "string", "amortdate": "date", "value": "double"}
    of = {"isin": "string", "secid": "string", "offerdate": "date", "offertype": "string"}
    coupons = [["RUX", "RUX", f"2030-0{i}-01", 1.0] for i in range(1, 4)]
    amort = [["RUX", "RUX", "2031-01-01", 1000.0]]
    stats_doc = {"coupons": _blk(cp, coupons), "coupons.cursor": _cur(3), "amortizations": _blk(am, amort),
                 "amortizations.cursor": _cur(1), "offers": _blk(of, [["RUX", "RUX", "2029-01-01", "Оферта"]])}
    gen_doc = {"coupons": _blk(cp, coupons), "amortizations": _blk(am, amort),
               "offers": _blk(of, [["RUX", "RUX", None, "Оферта/Погашение"], ["RUX", "RUX", "2029-01-01", "Оферта"]])}
    stask = REGISTRY["bondization_sec"].task("RUX", 0, secid="RUX")
    stask.attempts = 1
    route = lambda path, q, n: stats_doc if path.startswith(bonds.BZ_PATH) else gen_doc      # noqa: E731
    rctx = RouteCtx(p, st, {}, extra={"route": route})
    n = await REGISTRY["bondization_sec"].run(rctx, stask)
    of_f = p.lake / "bondization_sec" / "block=offers" / "RUX.parquet"
    notes = st.kv_get("notes/bondization_sec/RUX", [])
    check(n == 6 and rctx.requests == 2 and pq.read_table(of_f).num_rows == 2
          and read_meta(of_f)["src"] == "/securities/RUX/bondization",
          f"bondization_sec: both paths read, offers from the fuller path ({n} rows)")
    check(len(notes) == 1 and notes[0].startswith("offers: statistics path 1 rows, /securities path 2"),
          f"bondization_sec: path difference noted ({notes})")
    bad_doc = {k: v for k, v in stats_doc.items() if k != "coupons.cursor"}
    rctx = RouteCtx(p, st, {}, extra={"route": lambda path, q, n: bad_doc if path.startswith(bonds.BZ_PATH)
                                      else gen_doc})
    try:
        await REGISTRY["bondization_sec"].run(rctx, stask)
        check(False, "bondization_sec: missing coupons.cursor must raise IncompleteData")
    except bonds.IncompleteData:
        check(True, "bondization_sec: missing coupons.cursor -> IncompleteData")
    st.close()
    await offline_review2()


async def offline_review2() -> None:
    """Second review's fixes, without network: bare CLI list options, partial zcyc months re-planned whole, pagers that
    must not trust a server that ignores `start`, the yearyields count."""
    print("== offline review 2 fixes")
    if (ROOT / "offline_review2").exists():
        shutil.rmtree(ROOT / "offline_review2")
    p = get_paths(ROOT / "offline_review2")
    st = State(p.state / "tasks.sqlite")
    ctx = Ctx(p, st, {})
    # 1. bare CLI values: `-o secids=RU000A10DBB8` arrives as a str, `-o windows=2001` as an int
    check(bonds._as_list("RU000A10DBB8") == ["RU000A10DBB8"] and bonds._as_list(2001) == ["2001"]
          and bonds._as_list("le1999, ge2050") == ["le1999", "ge2050"] and bonds._as_list(None) is None
          and bonds._as_list(["a", 1]) == ["a", "1"], "_as_list: bare str / int / comma list / list")
    ts = await REGISTRY["bondization_sec"].plan(ctx, secids="RU000A10DBB8")
    check([t.key for t in ts] == ["RU000A10DBB8"], f"bondization_sec secids=<bare str>: one task, not one per "
                                                   f"character ({[t.key for t in ts][:4]})")
    ts = await REGISTRY["bondization"].plan(ctx, snapshot="2026-09-26", windows=2001)
    ts2 = await REGISTRY["bondization"].plan(ctx, snapshot="2026-09-26", windows="le1999,ge2050")
    check([t.key for t in ts] == ["full/2026-09-26/2001"] and len(ts2) == 2, "bondization windows=<int> / <a,b>")
    try:
        await REGISTRY["bondization"].plan(ctx, windows=["1999"])
        check(False, "bondization: an unknown window must be rejected")
    except ValueError:
        check(True, "bondization: unknown window rejected (it would plan nothing silently)")

    # 2. zcyc: a month planned with start/end is re-planned whole by the next full plan (same key, same file)
    zc = REGISTRY["zcyc"]
    part = await zc.plan(ctx, start="2024-04-26", end="2024-05-01")
    st.add(part)
    st.db.execute("UPDATE tasks SET status='done' WHERE dataset='zcyc'")
    whole = await zc.plan(ctx)
    st.add(whole)
    rows_ = {k: (s, json.loads(prm)) for k, s, prm in
             st.db.execute("SELECT key, status, params FROM tasks WHERE dataset='zcyc'").fetchall()}
    check(all(rows_[k][0] == "pending" and bonds._covers_month(rows_[k][1]) and rows_[k][1]["end"] is None
              for k in ("2024-04", "2024-05")), f"zcyc: partial months 2024-04/05 re-queued with whole-month params "
                                                f"({ {k: rows_[k] for k in ('2024-04', '2024-05')} })")
    check(any("re-planned as whole months" in e for e in ctx.extra.get("plan_errors", [])), "zcyc: re-plan logged")
    st.db.execute("UPDATE tasks SET status='done' WHERE dataset='zcyc'")
    ctx.extra.clear()
    await zc.plan(ctx)
    check(st.count(dataset="zcyc", status="pending") == 0 and not ctx.extra.get("plan_errors"),
          "zcyc: a second full plan re-queues nothing (whole months stay done)")
    check(bonds._covers_month({"year": 2024, "month": 5, "lo": "2024-04-26", "end": None})
          and not bonds._covers_month({"year": 2024, "month": 4, "lo": "2024-04-26", "end": None})
          and not bonds._covers_month({"year": 2024, "month": 5, "lo": "2014-01-06", "end": "2024-05-01"})
          and bonds._covers_month({"year": 2014, "month": 1, "lo": "2014-01-06", "end": None}),
          "_covers_month: month start / ZCYC_FROM / end")
    st.add(await zc.plan(ctx, start="2024-04-26", end="2024-04-30"))  # a partial plan never narrows a known month
    check(json.loads(st.db.execute("SELECT params FROM tasks WHERE dataset='zcyc' AND key='2024-04'").fetchone()[0])
          ["end"] is None, "zcyc: a later partial plan keeps the whole-month task")

    # 3. a server that ignores `start`: bondization and yields pagers stop with IncompleteData
    ds = REGISTRY["bondization"]
    task = ds.task("full/1999-01-01/2001", 0, scope="full", snapshot="1999-01-01", window="2001", lo="2001-01-01",
                   hi="2001-12-31")
    for att in (1, bonds.LENIENT_ATTEMPT):
        task.attempts = att
        fctx = RouteCtx(p, st, {}, extra={"route": lambda path, q, n: _bz_doc(0, 250, 100)})
        try:
            await ds.run(fctx, task)
            check(False, f"bondization, start ignored, attempt {att}: IncompleteData expected")
        except bonds.IncompleteData as e:
            check("repeats the previous page" in str(e) and fctx.requests == 2,
                  f"bondization, start ignored, attempt {att}: IncompleteData after 2 pages (never lenient)")
    d = dt.date(2026, 9, 24)
    same = {"history_yields": _blk({"tradedate": "date", "secid": "string", "boardid": "string"},
                                   [[d.isoformat(), f"S{i}", "TQCB"] for i in range(100)])}
    yctx = RouteCtx(p, st, {}, extra={"route": lambda path, q, n: same})
    try:
        await asyncio.wait_for(REGISTRY["bond_yields"]._fetch(yctx, d, 250), 5)
        check(False, "bond_yields, start ignored: IncompleteData expected")
    except bonds.IncompleteData as e:
        check("repeats the previous page" in str(e) and yctx.requests == 2,
              f"bond_yields, start ignored: IncompleteData after 2 pages, no endless loop ({yctx.requests})")

    def ypage(path, q, n):                              # exactly 200 rows: pages 100, 100, then an empty page
        if path == bonds.H_PATH:
            return {"history.cursor": _cur(200)}
        s0 = int(q.get("start", 0))
        return {"history_yields": _blk({"tradedate": "date", "secid": "string", "boardid": "string"},
                                       [[d.isoformat(), f"S{i}", "TQCB"] for i in range(s0, min(s0 + 100, 200))])}
    ytask = REGISTRY["bond_yields"].task(d.isoformat(), 0, date=d.isoformat())
    ytask.attempts = 1
    yctx = RouteCtx(p, st, {}, extra={"route": ypage})
    n = await REGISTRY["bond_yields"].run(yctx, ytask)
    check(n == 200 and yctx.requests == 4 and st.kv_get(f"notes/bond_yields/{d}") is None,
          f"bond_yields: TOTAL = 2 full pages -> empty 3rd page ends the day ({n} rows, {yctx.requests} requests)")

    # 4. zcyc: yearyields without the full term grid is a (soft) anomaly
    one = lambda **k: pa.table({"tradedate": [d], **{a: [v] for a, v in k.items()}})          # noqa: E731
    yy = pa.table({"tradedate": [d] * 10, "period": [float(i) for i in range(10)], "value": [1.0] * 10})
    tabs = {"params": one(b1=1.0), "yearyields": yy, "securities": one(secid="X"), "maxdates": one(months=1)}
    check(bonds.Zcyc._day_issues(tabs, d) == ["10 yearyields rows (expected 11)"], "zcyc: 10 of 11 yearyields -> issue")
    st.close()


def _bz_page(start: int, totals: dict[str, int]) -> dict:
    """A synthetic market-wide bondization page at `start`: min(100, TOTAL - start) unique rows in every block."""
    out = {}
    for b, col, day in (("coupons", "coupondate", "2001-06-01"), ("amortizations", "amortdate", "2001-07-01"),
                        ("offers", "offerdate", "2001-08-01")):
        n = max(0, min(100, totals.get(b, 0) - start))
        out[b] = _blk({"isin": "string", "secid": "string", col: "date", "value": "double"},
                      [[f"RU{start + i:010d}", f"S{start + i}", day, 1.0] for i in range(n)])
        out[f"{b}.cursor"] = {"columns": ["INDEX", "TOTAL", "PAGESIZE"], "data": [[start, totals.get(b, 0), 100]]}
    return out


async def offline_review3() -> None:
    """Third review's fixes, without network. A GAP (a whole block / day empty while a reference says it has rows) is
    strict before LENIENT_ATTEMPT (IncompleteData, raised before the second read) and accepted with a note from it;
    a curve day must carry securities and maxdates; a yields page without its block is damage, never the end of the
    day; bondization_sec never keeps rows of another secid; a bondization block that ends exactly on a page boundary
    while the shared start goes on; a stable shortfall of a few month-end rows is still accepted at once."""
    print("== offline review 3 fixes")
    root = ROOT / "offline_review3"
    shutil.rmtree(root, ignore_errors=True)
    p = get_paths(root)
    st = State(p.state / "tasks.sqlite")
    lenient = bonds.LENIENT_ATTEMPT
    d = dt.date(2026, 9, 24)
    ds_ = d.isoformat()

    async def attempt(task, route, att: int):
        """Run `task` as runner attempt `att` -> (rows or the IncompleteData raised, requests made)."""
        task.attempts = att
        rctx = RouteCtx(p, st, {}, extra={"route": route})
        try:
            return await REGISTRY[task.dataset].run(rctx, task), rctx.requests
        except bonds.IncompleteData as e:
            return e, rctx.requests

    def kv(task) -> list:
        return st.kv_get(f"notes/{task.dataset}/{task.key}", [])

    # 1. zcyc day validator: every block of a curve day is required (the real backfill had all four on 3 202 days)
    e = lambda: pa.table({"tradedate": pa.array([], pa.date32())})                            # noqa: E731
    one = lambda **k: pa.table({"tradedate": [d], **{a: [v] for a, v in k.items()}})           # noqa: E731
    yy11 = pa.table({"tradedate": [d] * 11, "period": [0.25, 0.5, 0.75, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 15.0, 20.0],
                     "value": [1.0] * 11})
    full = {"params": one(b1=1.0), "yearyields": yy11, "securities": one(secid="X"), "maxdates": one(months=1)}
    closed = {"params": e(), "yearyields": e(), "securities": e(), "maxdates": one(months=272)}
    check(bonds.Zcyc._day_gaps(full) == [] and bonds.Zcyc._day_issues(full, d) == [], "zcyc: full curve day, no gap")
    check(bonds.Zcyc._day_gaps({**full, "securities": e()}) == ["params without securities"]
          and bonds.Zcyc._day_gaps({**full, "maxdates": e()}) == ["params without maxdates"]
          and bonds.Zcyc._day_gaps({**full, "yearyields": e()}) == ["params without yearyields"],
          "zcyc: a curve day without securities / maxdates / yearyields is a gap (securities, maxdates: new)")
    check(bonds.Zcyc._day_gaps(closed) == [] and bonds.Zcyc._day_issues(closed, d) == [],
          "zcyc: closure day (maxdates only) is not a gap")

    # 2. zcyc month task: a curve day without securities fails attempts 1-2, is confirmed and noted from LENIENT_ATTEMPT
    prm = {"b1": 1579.381757, "b2": -441.54878, "b3": -327.204328, "t1": 0.545248, **{f"g{i}": 0.0 for i in range(1, 10)}}
    periods = yy11.column("period").to_pylist()

    def zroute(path, q, n):
        return {"params": _blk({"tradedate": "date", "tradetime": "time", **{k: "double" for k in prm}},
                               [[ds_, "18:54:59", *prm.values()]]),
                "yearyields": _blk({"tradedate": "date", "tradetime": "time", "period": "double", "value": "double"},
                                   [[ds_, "18:54:59", x, bonds.gcurve_yield(prm, x)] for x in periods]),
                "securities": _blk({"tradedate": "date", "secid": "string"}, []),
                "maxdates": _blk({"tradedate": "date", "maxdate": "date", "months": "int32"}, [[ds_, "2044-07-20", 272]])}
    zt = REGISTRY["zcyc"].task("2026-09", 0, year=2026, month=9, lo=ds_, end=ds_)
    r1, n1 = await attempt(zt, zroute, 1)
    check(isinstance(r1, bonds.IncompleteData) and "params without securities" in str(r1) and n1 == 1,
          f"zcyc gap, attempt 1: IncompleteData before the second read ({n1} request)")
    r3, n3 = await attempt(zt, zroute, lenient)
    zdir = p.lake / "zcyc"
    check(r3 == 13 and n3 == 2 and (zdir / "block=params" / "year=2026" / "2026-09.parquet").exists()
          and not (zdir / "block=securities" / "year=2026" / "2026-09.parquet").exists()
          and any("params without securities (confirmed" in x for x in kv(zt)),
          f"zcyc gap, attempt {lenient}: confirmed by a second read, day written without securities, noted ({r3}, {n3})")

    # 3. bond_yields: history TOTAL 250 and not one yields row = a gap; a page without its block = damage
    def yroute_empty(path, q, n):
        if path == bonds.H_PATH:
            return {"history.cursor": _cur(250)}
        return {"history_yields": _blk({"tradedate": "date", "secid": "string", "boardid": "string"}, [])}
    yt = REGISTRY["bond_yields"].task(ds_, 0, date=ds_)
    yf = p.lake / "bond_yields" / "year=2026" / f"{ds_}.parquet"
    yf.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"x": [1]}), yf)                                        # stale file of an earlier run
    r1, n1 = await attempt(yt, yroute_empty, 1)
    check(isinstance(r1, bonds.IncompleteData) and "0 rows while history TOTAL 250" in str(r1) and n1 == 2
          and yf.exists(), f"yields gap, attempt 1: IncompleteData, stale file untouched ({n1} requests)")
    r3, n3 = await attempt(yt, yroute_empty, lenient)
    check(r3 == 0 and n3 == 4 and not yf.exists() and any("rows 0 != history TOTAL 250 (confirmed" in x for x in kv(yt)),
          f"yields gap, attempt {lenient}: confirmed, done without a file, noted ({n3} requests)")

    def yroute_damaged(path, q, n):
        if path == bonds.H_PATH:
            return {"history.cursor": _cur(150)}
        if int(q.get("start", 0)) == 0:
            return {"history_yields": _blk({"tradedate": "date", "secid": "string", "boardid": "string"},
                                           [[ds_, f"S{i}", "TQCB"] for i in range(100)])}
        return {"_elapsed": 0.1, "_empty_body": True}                        # what http.Client returns for an empty body
    for att in (1, lenient):
        r, n = await attempt(yt, yroute_damaged, att)
        check(isinstance(r, bonds.IncompleteData) and "no history_yields block" in str(r) and n == 3,
              f"yields, page 2 without its block (attempt {att}): IncompleteData, not a 100-row day ({n} requests)")

    # 4. zcyc_intraday: EOD params exist, the intraday day is empty
    def iroute(path, q, n):
        cols = {"tradedate": "date", "tradetime": "time", **{k: "double" for k in G_COLS}}
        if path == bonds.ZCYC_INTRA:
            return {"params": _blk(cols, [])}
        return {"params": _blk(cols, [[ds_, "18:54:59", *([1.0] * len(G_COLS))]])}
    it = REGISTRY["zcyc_intraday"].task(ds_, 0, date=ds_)
    r1, n1 = await attempt(it, iroute, 1)
    check(isinstance(r1, bonds.IncompleteData) and "intraday empty while EOD params exist" in str(r1) and n1 == 2,
          f"intraday gap, attempt 1: IncompleteData ({n1} requests)")
    r3, n3 = await attempt(it, iroute, lenient)
    check(r3 == 0 and n3 == 4 and any("intraday empty while EOD params exist (confirmed" in x for x in kv(it)),
          f"intraday gap, attempt {lenient}: confirmed, done without a file, noted")

    # 5. monthendaccints: an empty date is a gap; a stable shortfall of a few rows is accepted at once (real source:
    #    18 of 84 dates, e.g. 2013-11-30 answers 1 182 rows for securities_count 1 188)
    def mroute(n_rows: int):
        def route(path, q, n):
            return {"monthend_accints": _blk({"tradedate": "date", "secid": "string", "accint": "double"},
                                             [[ds_, f"RU{i:010d}", 1.0] for i in range(n_rows)]),
                    "monthend_accints.index": _blk({"tradedate": "date", "securities_count": "int32"}, [[ds_, 5]])}
        return route
    mt = REGISTRY["monthendaccints"].task(ds_, 0, date=ds_, count=5)
    r1, n1 = await attempt(mt, mroute(0), 1)
    check(isinstance(r1, bonds.IncompleteData) and "0 rows while securities_count 5" in str(r1) and n1 == 1,
          f"monthendaccints empty date, attempt 1: IncompleteData ({n1} request)")
    r3, n3 = await attempt(mt, mroute(0), lenient)
    check(r3 == 0 and n3 == 2 and any("rows 0 != securities_count 5 (confirmed" in x for x in kv(mt)),
          f"monthendaccints empty date, attempt {lenient}: confirmed and noted")
    r1, n1 = await attempt(mt, mroute(3), 1)
    mf = p.lake / "monthendaccints" / "year=2026" / f"{ds_}.parquet"
    check(r1 == 3 and n1 == 2 and pq.read_table(mf).num_rows == 3
          and kv(mt) == ["rows 3 != securities_count 5 (confirmed by a second fetch)"],
          "monthendaccints shortfall 3 of 5 (like the real 2009-2013 dates): accepted on attempt 1 with a note")

    # 6. bondization_sec: the statistics path answers rows of another secid (e.g. a parent resource) -> dropped
    cp = {"isin": "string", "secid": "string", "coupondate": "date", "value": "double"}
    own = [["RUX", "RUX", f"2030-0{i}-01", 1.0] for i in (1, 2)]
    foreign = [["RUY", "RUY", f"2031-0{i}-01", 2.0] for i in (1, 2, 3)]
    empty = {b: _blk({"isin": "string", "secid": "string"}, []) for b in ("amortizations", "offers")}
    sdoc = {"coupons": _blk(cp, own + foreign), "coupons.cursor": _cur(5), "amortizations.cursor": _cur(0), **empty}
    gdoc = {"coupons": _blk(cp, own), **empty}
    stask = REGISTRY["bondization_sec"].task("RUX", 0, secid="RUX")
    r, n = await attempt(stask, lambda path, q, k: sdoc if path.startswith(bonds.BZ_PATH) else gdoc, 1)
    cf = p.lake / "bondization_sec" / "block=coupons" / "RUX.parquet"
    check(r == 2 and set(pq.read_table(cf).column("secid").to_pylist()) == {"RUX"}
          and any("rows of other secids ['RUY']" in x and "dropped" in x for x in kv(stask)),
          f"bondization_sec: rows of another secid dropped, not kept as the 'fuller' answer ({r} rows, {kv(stask)})")

    # 7. bondization: a block that ends exactly on a page boundary while the shared start goes on (real window 2046:
    #    amortizations 400 = 4 full pages, coupons 781)
    tot = {"coupons": 250, "amortizations": 200}
    bt = REGISTRY["bondization"].task("full/1999-01-01/2001", 0, scope="full", snapshot="1999-01-01", window="2001",
                                      lo="2001-01-01", hi="2001-12-31")
    r, n = await attempt(bt, lambda path, q, k: _bz_page(int(q["start"]), tot), 1)
    bdir = p.lake / "bondization"
    got = {b: pq.read_table(bdir / f"block={b}" / "scope=full" / "snapshot=1999-01-01" / "2001.parquet").num_rows
           for b in tot}
    check(r == 450 and n == 3 and got == tot and not kv(bt) and not (bdir / "block=offers").exists(),
          f"bondization: amortizations end on a page boundary (200) while coupons go on (250): 3 pages, {got}")
    st.close()


def _cli(root: Path, *args: str) -> str:
    """Run the real CLI (`python -m moexdata --root R ...`): the -o values go through its JSON parsing."""
    import subprocess
    r = subprocess.run([sys.executable, "-m", "moexdata", "--root", str(root), *args], capture_output=True,
                       text=True, timeout=300)
    if r.returncode:
        print(r.stdout[-2000:], r.stderr[-2000:])
    return r.stdout + r.stderr


async def review2_live() -> None:
    """Second review's live sample on its own root, other dates / instruments than both earlier samples (~80 requests):
    a multi-page year window (2004: 660 coupons, 8 amortizations, no offers -> 7 pages, last one 60 rows), an amortizing
    OFZ and a floater per security (planned through the CLI with bare values), zcyc / intraday / yields around the
    2021-02-20 working Saturday, the 02-21 Sunday and the 02-23 weekday holiday (02-22 was a trading Monday), two
    other month-end dates, idempotent re-runs."""
    print("\n== review 2: live sample on", REVIEW2_ROOT)
    if REVIEW2_ROOT.exists():
        shutil.rmtree(REVIEW2_ROOT)
    p = get_paths(REVIEW2_ROOT)
    lake = p.lake
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
    snap = today.isoformat()
    sec_ids = ["SU46012RMFS9", "RU000A107GC2"]          # amortizing OFZ 46012; floater DOM.RF 2P3 (RUONIA)
    out = _cli(REVIEW2_ROOT, "plan", "bondization", "-o", "windows=2004")
    out += _cli(REVIEW2_ROOT, "plan", "bondization_sec", "-o", f"secids={sec_ids[0]},{sec_ids[1]}")
    st = State(p.state / "tasks.sqlite")
    keys = sorted(st.db.execute("SELECT dataset || ':' || key FROM tasks").fetchall())
    st.close()
    check([k[0] for k in keys] == [f"bondization:full/{snap}/2004", f"bondization_sec:{sec_ids[1]}",
                                   f"bondization_sec:{sec_ids[0]}"],
          f"CLI plan with bare -o values: exactly the 3 intended tasks ({[k[0] for k in keys]})")
    await plan("zcyc", REVIEW2_ROOT, start="2021-02-19", end="2021-02-23")
    await plan("zcyc_intraday", REVIEW2_ROOT, start="2021-02-19", end="2021-02-23")
    await plan("bond_yields", REVIEW2_ROOT, start="2021-02-20", end="2021-02-21")
    await plan("bond_yields", REVIEW2_ROOT, start="2021-02-23", end="2021-02-23")   # weekday holiday
    st = State(p.state / "offline.sqlite")
    async with Client("iss", rate=2) as c:
        mctx = Ctx(p, st, {"iss": c})
        idx = sorted(t.p["date"] for t in await REGISTRY["monthendaccints"].plan(mctx))
        REQ["plan"] += mctx.requests
    st.close()
    mdates = [idx[1], idx[-2]]                          # 2nd oldest and 2nd newest (earlier samples: 1st, last, middle)
    mea = await plan("monthendaccints", REVIEW2_ROOT, dates=mdates + ["2020-01-15"])
    check(sorted(t.key for t in mea) == sorted(mdates), f"monthendaccints: a date outside the index is not planned")
    ds_all = ["bondization", "bondization_sec", "zcyc", "zcyc_intraday", "bond_yields", "monthendaccints"]
    await drain(REVIEW2_ROOT, ds_all)
    st = State(p.state / "tasks.sqlite")
    bad = st.db.execute("SELECT dataset, key, status, error FROM tasks WHERE status != 'done'").fetchall()
    check(not bad, f"review2: all tasks done ({[b[:3] + (str(b[3])[:200],) for b in bad]})")
    notes = st.db.execute("SELECT k, v FROM kv WHERE k LIKE 'notes/%'").fetchall()
    tnotes = st.db.execute("SELECT dataset, key, note FROM tasks WHERE note IS NOT NULL").fetchall()
    check(not notes and not tnotes, f"review2: no anomaly notes in kv / tasks.note ({notes[:3]} {tnotes[:3]})")
    zreq = st.db.execute("SELECT requests FROM tasks WHERE dataset='zcyc' AND key='2021-02'").fetchone()[0]
    # 5 days + 1 re-read of the empty weekday 02-23 (holiday) = 6; get_retry_empty may add up to 2 reads to each of the
    # 3 empty answers when ISS is slow (> 1.5 s), so an exact 6 would fail spuriously (third review)
    check(6 <= zreq <= 12, f"zcyc 2021-02-19..23: 5 days + 1 re-read of the empty weekday 02-23 (holiday) = 6 "
                           f"requests, + slow-empty retries ({zreq})")
    st.close()

    async with Client("iss", rate=2) as c:
        # ── bondization window 2004: 7 pages, blocks of different length on one shared start ────────────────────
        doc = await c.get(BZ_PATH, {"limit": 1, "start": 0, "from": "2004-01-01", "till": "2004-12-31"})
        REQ["check"] += 1
        base = lake / "bondization"
        for b, col, key in (("coupons", "coupondate", ["secid", "coupondate"]),
                            ("amortizations", "amortdate", ["secid", "amortdate", "data_source"]),
                            ("offers", "offerdate", None)):
            total = cursor(doc, b)["TOTAL"]
            f = base / f"block={b}" / "scope=full" / f"snapshot={snap}" / "2004.parquet"
            n = read(f).num_rows if f.exists() else 0
            check(n == total and (total > 0) == f.exists(), f"2004/{b}: rows {n} == cursor TOTAL {total}")
            if not n:
                continue
            x = read(f)
            vals = x.column(col).to_pylist()
            check(all(v is not None and dt.date(2004, 1, 1) <= v <= dt.date(2004, 12, 31) for v in vals),
                  f"2004/{b}: every {col} inside 2004")
            k = list(zip(*[x.column(c_).to_pylist() for c_ in key]))
            check(len(set(k)) == len(k), f"2004/{b}: key {key} unique ({len(k)} rows)")
        if (base / "block=coupons").exists():
            cp = read(base / "block=coupons" / "scope=full" / f"snapshot={snap}" / "2004.parquet")
            check(cp.num_rows > 600 and cp.num_rows % 100 != 0, f"2004/coupons: several pages, a partial last page "
                                                                 f"({cp.num_rows})")

        # ── per security: amortizing OFZ and a floater, rows == /securities path ────────────────────────────────
        for s in sec_ids:
            ref = await c.get(f"/securities/{s}/bondization", {"limit": "unlimited"})
            REQ["check"] += 1
            for b in ("coupons", "amortizations", "offers"):
                f = lake / "bondization_sec" / f"block={b}" / f"{s}.parquet"
                n = read(f).num_rows if f.exists() else 0
                check(n == len(ref[b]["data"]), f"sec {s}/{b}: rows {n} == /securities path {len(ref[b]['data'])}")
        am = read(lake / "bondization_sec" / "block=amortizations" / "SU46012RMFS9.parquet")
        cp = read(lake / "bondization_sec" / "block=coupons" / "SU46012RMFS9.parquet")
        vp = sum(v or 0 for v in am.column("valueprc").to_pylist())
        check(am.num_rows >= 6 and abs(vp - 100) < 0.01 and cp.num_rows >= 27,
              f"SU46012RMFS9: {am.num_rows} amortizations summing to {vp:.4f} % of face, {cp.num_rows} coupons")
        fl = read(lake / "bondization_sec" / "block=coupons" / "RU000A107GC2.parquet").to_pylist()
        fut = [r for r in fl if r["coupondate"] and r["coupondate"] > today + dt.timedelta(days=40)]
        past = [r for r in fl if r["coupondate"] and r["coupondate"] < today]
        check(fut and all(r["value"] is None for r in fut) and past and all(r["value"] is not None for r in past),
              f"RU000A107GC2 floater: future coupon values null ({len(fut)}), past filled ({len(past)}) -- nulls kept")

        # ── zcyc + intraday + yields around the 2021-02-20 working Saturday / 02-21 Sunday / 02-23 holiday ───────
        z = lake / "zcyc"
        prm = read(z / "block=params" / "year=2021" / "2021-02.parquet")
        pdays = sorted(prm.column("tradedate").to_pylist())
        check(pdays == [dt.date(2021, 2, 19), dt.date(2021, 2, 20), dt.date(2021, 2, 22)],
              f"zcyc 2021-02-19..23: curve on Fri 19, working Sat 20, Mon 22; none on Sun 21 and Tue 23 ({pdays})")
        md = read(z / "block=maxdates" / "year=2021" / "2021-02.parquet")
        check(sorted(md.column("tradedate").to_pylist()) == pdays, "zcyc: maxdates only on the curve days")
        yy = read(z / "block=yearyields" / "year=2021" / "2021-02.parquet")
        pr = {r["tradedate"]: r for r in prm.to_pylist()}
        dev = max(abs(gcurve_yield(pr[r["tradedate"]], r["period"]) - r["value"]) for r in yy.to_pylist())
        check(yy.num_rows == 11 * len(pdays) and dev < 0.01,
              f"zcyc 2021-02: 11 yearyields a day ({yy.num_rows}), formula dev {dev:.5f}")
        idays = sorted(dt.date.fromisoformat(f.stem) for f in (lake / "zcyc_intraday").glob("year=2021/*.parquet"))
        check(idays == pdays, f"intraday files exactly on the curve days ({idays})")
        for day in idays:
            x = read(lake / "zcyc_intraday" / "year=2021" / f"{day}.parquet")
            last, e = x.slice(x.num_rows - 1).to_pylist()[0], pr[day]
            tt = x.column("tradetime").to_pylist()
            check(last["tradetime"] == e["tradetime"] and all(abs(last[k] - e[k]) < 1e-9 for k in G_COLS)
                  and all(a <= b for a, b in zip(tt, tt[1:])) and set(x.column("tradedate").to_pylist()) == {day},
                  f"intraday {day}: {x.num_rows} rows ascending, last row == EOD params {e['tradetime']}")
        ref19 = ROOT / "lake" / "zcyc_intraday" / "year=2019" / "2019-11-15.parquet"
        if ref19.exists() and idays:
            check(pq.read_schema(lake / "zcyc_intraday" / "year=2021" / f"{idays[0]}.parquet").remove_metadata()
                  == pq.read_schema(ref19).remove_metadata(), "intraday schema 2021 == 2019")
        for day in ("2021-02-20", "2021-02-21", "2021-02-23"):
            h = await c.get("/history/engines/stock/markets/bonds/securities",
                            {"date": day, "limit": 1, "iss.only": "history.cursor"})
            REQ["check"] += 1
            total = cursor(h, "history")["TOTAL"]
            f = lake / "bond_yields" / "year=2021" / f"{day}.parquet"
            n = read(f).num_rows if f.exists() else 0
            check(n == total and (total > 0) == f.exists(), f"yields {day}: rows {n} == history TOTAL {total}")
        ysat = lake / "bond_yields" / "year=2021" / "2021-02-20.parquet"
        check(ysat.exists() and read(ysat).column("effectiveyield").null_count < read(ysat).num_rows,
              "yields 2021-02-20 (working Saturday): a file with filled yields")
        ref17 = ROOT / "lake" / "bond_yields" / "year=2017" / "2017-12-25.parquet"
        if ref17.exists() and ysat.exists():
            check(pq.read_schema(ysat).remove_metadata() == pq.read_schema(ref17).remove_metadata(),
                  "yields schema 2021 == 2017 (names and types)")

        # ── month-end accrued interest on two other index dates ─────────────────────────────────────────────────
        cnt = {t.key: t.p["count"] for t in mea}
        for ds in mdates:
            x = read(lake / "monthendaccints" / f"year={ds[:4]}" / f"{ds}.parquet")
            sids = x.column("secid").to_pylist()
            check(x.num_rows == cnt[ds] and len(set(sids)) == len(sids)
                  and set(x.column("tradedate").to_pylist()) == {dt.date.fromisoformat(ds)},
                  f"monthendaccints {ds}: rows {x.num_rows} == securities_count {cnt[ds]}, unique secid, one date")

    # ── idempotency: re-run the paged window and the zcyc month -> identical files ─────────────────────────────
    targets = {("bondization", f"full/{snap}/2004"): base / "block=coupons" / "scope=full" / f"snapshot={snap}"
               / "2004.parquet",
               ("zcyc", "2021-02"): z / "block=securities" / "year=2021" / "2021-02.parquet"}
    before = {k: (read(f), read_meta(f)) for k, f in targets.items() if f.exists()}
    check(len(before) == len(targets), f"review2 idempotency: target files exist ({list(before)})")
    st = State(p.state / "tasks.sqlite")
    for (ds, key) in targets:
        st.requeue(ds, [key])
    st.close()
    await drain(REVIEW2_ROOT, ["bondization", "zcyc"])
    for k, (t1, m1) in before.items():
        t2, m2 = read(targets[k]), read_meta(targets[k])
        same_meta = {a: b for a, b in m1.items() if a != "fetched_at"} == {a: b for a, b in m2.items()
                                                                          if a != "fetched_at"}
        check(_same_file(t1, t2) and same_meta, f"idempotent re-run {k[0]} {k[1]}: identical file")


async def review3_live() -> None:
    """Third review's live sample on its own root (~85 requests), other dates / instruments than the three earlier ones:
    - bondization window 2046 (all events in the future): amortizations end exactly on a page boundary (400 = 4 full
      pages on 2026-09-26) while the shared start goes on to 781 coupons (8 pages);
    - bondization_sec for two listed bonds absent from the market-wide snapshot (the real N on 2026-09-26 is 542:
      55 stock bonds of 1998-2004/2014 + 487 state-only): RU000A0JR1F6 (stock, till 2014-04-02: no schedule on either
      path) and SU46001RMFS2 (state only: a maturity row at most);
    - zcyc 2018-06-08..13: working Saturday 06-09, Monday 06-11 traded, holiday Tuesday 06-12 (re-read), Sunday;
    - zcyc + zcyc_intraday 2024-11-01..05: working Saturday 11-02, holiday Monday 11-04 (re-read), Sunday;
    - bond_yields on the working Saturday 2018-06-09, the holiday 2018-06-12 and the weekend-session Saturday 2026-09-19
      (bonds traded in session 5, history ts=3 TOTAL 0, no yields: done without a file and without a note);
    - monthendaccints 2013-11-30: the source answers fewer rows than its own securities_count on every read (one of
      18 such dates of the real backfill): file written, note in the file metadata, kv and tasks.note;
    - idempotent re-runs of the 2046 window, the zcyc month 2018-06 and the note-carrying month-end date."""
    print("\n== review 3: live sample on", REVIEW3_ROOT)
    if REVIEW3_ROOT.exists():
        shutil.rmtree(REVIEW3_ROOT)
    p = get_paths(REVIEW3_ROOT)
    lake = p.lake
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
    snap = today.isoformat()
    secs = ["RU000A0JR1F6", "SU46001RMFS2"]
    await plan("bondization", REVIEW3_ROOT, windows="2046")
    await plan("bondization_sec", REVIEW3_ROOT, secids=",".join(secs))
    await plan("zcyc", REVIEW3_ROOT, start="2018-06-08", end="2018-06-13")
    await plan("zcyc", REVIEW3_ROOT, start="2024-11-01", end="2024-11-05")
    await plan("zcyc_intraday", REVIEW3_ROOT, start="2024-11-01", end="2024-11-05")
    for day in ("2018-06-09", "2018-06-12", "2026-09-19"):
        await plan("bond_yields", REVIEW3_ROOT, start=day, end=day)
    mea = await plan("monthendaccints", REVIEW3_ROOT, dates="2013-11-30")
    ds_all = ["bondization", "bondization_sec", "zcyc", "zcyc_intraday", "bond_yields", "monthendaccints"]
    await drain(REVIEW3_ROOT, ds_all)
    st = State(p.state / "tasks.sqlite")
    bad = st.db.execute("SELECT dataset, key, status, error FROM tasks WHERE status != 'done'").fetchall()
    check(not bad, f"review3: all tasks done ({[b[:3] + (str(b[3])[:200],) for b in bad]})")
    kv_notes = dict(st.db.execute("SELECT k, v FROM kv WHERE k LIKE 'notes/%'").fetchall())
    t_notes = {f"{a}/{b}": c for a, b, c in
               st.db.execute("SELECT dataset, key, note FROM tasks WHERE note IS NOT NULL").fetchall()}
    zreq = dict(st.db.execute("SELECT key, requests FROM tasks WHERE dataset='zcyc'").fetchall())
    st.close()
    check(set(kv_notes) <= {"notes/monthendaccints/2013-11-30"} and set(t_notes) <= {"monthendaccints/2013-11-30"},
          f"review3: no anomaly notes except the month-end shortfall ({list(kv_notes)} {list(t_notes)})")
    # 6 days + re-read of 06-12 = 7; 5 days + re-read of 11-04 = 6; slow empty answers may add up to 2 reads each
    check(7 <= zreq.get("2018-06", 0) <= 13 and 6 <= zreq.get("2024-11", 0) <= 12,
          f"zcyc requests: 2018-06 7 (+ retries), 2024-11 6 (+ retries) ({zreq})")

    async with Client("iss", rate=2) as c:
        # ── bondization 2046: rows == independent TOTAL, a block ending on a page boundary, future dates ────────────
        doc = await c.get(BZ_PATH, {"limit": 1, "start": 0, "from": "2046-01-01", "till": "2046-12-31"})
        REQ["check"] += 1
        base = lake / "bondization"
        totals = {}
        for b, col, key in (("coupons", "coupondate", ["secid", "coupondate"]),
                            ("amortizations", "amortdate", ["secid", "amortdate", "data_source"]),
                            ("offers", "offerdate", ["secid", "offerdate", "offertype"])):
            totals[b] = total = cursor(doc, b)["TOTAL"]
            f = base / f"block={b}" / "scope=full" / f"snapshot={snap}" / "2046.parquet"
            n = read(f).num_rows if f.exists() else 0
            check(n == total and (total > 0) == f.exists(), f"2046/{b}: rows {n} == cursor TOTAL {total}")
            if not n:
                continue
            x = read(f)
            vals = x.column(col).to_pylist()
            check(all(v is not None and dt.date(2046, 1, 1) <= v <= dt.date(2046, 12, 31) for v in vals),
                  f"2046/{b}: every {col} inside 2046")
            k = list(zip(*[x.column(c_).to_pylist() for c_ in key]))
            check(len(set(k)) == len(k), f"2046/{b}: key {key} unique ({len(k)} rows)")
        boundary = [b for b, t in totals.items() if t and t % 100 == 0 and t < max(totals.values())]
        print(f"  (2046 TOTALs {totals}; blocks ending exactly on a page boundary before the last page: {boundary})")
        check(totals["coupons"] > 100 and totals["amortizations"] > 100,
              f"2046: several pages in two blocks of one shared start ({totals})")

        # ── bondization_sec: rows == /securities path, only the own secid ──────────────────────────────────────────
        for s in secs:
            ref = await c.get(f"/securities/{s}/bondization", {"limit": "unlimited"})
            REQ["check"] += 1
            for b in ("coupons", "amortizations", "offers"):
                f = lake / "bondization_sec" / f"block={b}" / f"{s}.parquet"
                n = read(f).num_rows if f.exists() else 0
                check(n == len(ref[b]["data"]), f"sec {s}/{b}: rows {n} == /securities path {len(ref[b]['data'])}")
                if n:
                    check(set(read(f).column("secid").to_pylist()) <= {s, None}, f"sec {s}/{b}: only its own secid")
        check(not list((lake / "bondization_sec").glob("*/RU000A0JR1F6.parquet")),
              "sec RU000A0JR1F6 (stock bond missing from the snapshot, no schedule anywhere): done without files")

        # ── zcyc 2018-06 and 2024-11: curve days, blocks per day, formula ─────────────────────────────────────────
        z = lake / "zcyc"
        expect = {"2018-06": [dt.date(2018, 6, 8), dt.date(2018, 6, 9), dt.date(2018, 6, 11), dt.date(2018, 6, 13)],
                  "2024-11": [dt.date(2024, 11, 1), dt.date(2024, 11, 2), dt.date(2024, 11, 5)]}
        eod = {}
        for ym, want in expect.items():
            y = ym[:4]
            prm = read(z / "block=params" / f"year={y}" / f"{ym}.parquet")
            yy = read(z / "block=yearyields" / f"year={y}" / f"{ym}.parquet")
            sc = read(z / "block=securities" / f"year={y}" / f"{ym}.parquet")
            md = read(z / "block=maxdates" / f"year={y}" / f"{ym}.parquet")
            pdays = sorted(prm.column("tradedate").to_pylist())
            check(pdays == want, f"zcyc {ym}: curve exactly on {[str(x) for x in want]} ({[str(x) for x in pdays]})")
            per_day = {}
            for v in sc.column("tradedate").to_pylist():
                per_day[v] = per_day.get(v, 0) + 1
            check(yy.num_rows == 11 * len(pdays) and sorted(md.column("tradedate").to_pylist()) == pdays
                  and sorted(per_day) == pdays and min(per_day.values()) >= 11,
                  f"zcyc {ym}: 11 yearyields, 1 maxdates and >= 11 securities per curve day ({per_day})")
            pr = {r["tradedate"]: r for r in prm.to_pylist()}
            eod.update(pr)
            dev = max(abs(gcurve_yield(pr[r["tradedate"]], r["period"]) - r["value"]) for r in yy.to_pylist())
            check(dev < 0.01, f"zcyc {ym}: formula reproduces yearyields (max dev {dev:.5f})")
        for rel, ref in (("zcyc/block=securities/year=2018/2018-06.parquet",
                          "zcyc/block=securities/year=2014/2014-01.parquet"),
                         ("zcyc/block=params/year=2018/2018-06.parquet", "zcyc/block=params/year=2014/2014-01.parquet")):
            if (ROOT / "lake" / ref).exists():
                check(pq.read_schema(lake / rel).remove_metadata()
                      == pq.read_schema(ROOT / "lake" / ref).remove_metadata(),
                      f"schema {rel.split('/')[1]} 2018-06 == 2014-01")

        # ── zcyc_intraday 2024-11-01..05: files exactly on curve days, last row == EOD (cross-dataset) ───────────
        idays = sorted(dt.date.fromisoformat(f.stem) for f in (lake / "zcyc_intraday").glob("year=2024/*.parquet"))
        check(idays == expect["2024-11"], f"intraday files exactly on the curve days ({[str(x) for x in idays]})")
        for day in idays:
            x = read(lake / "zcyc_intraday" / "year=2024" / f"{day}.parquet")
            last, e = x.slice(x.num_rows - 1).to_pylist()[0], eod[day]
            tt = x.column("tradetime").to_pylist()
            check(x.num_rows > 1000 and last["tradetime"] == e["tradetime"]
                  and all(abs(last[k] - e[k]) < 1e-9 for k in G_COLS) and all(a < b for a, b in zip(tt, tt[1:]))
                  and set(x.column("tradedate").to_pylist()) == {day},
                  f"intraday {day}: {x.num_rows} rows, strictly ascending, last row == EOD params {e['tradetime']}")
        ref19 = ROOT / "lake" / "zcyc_intraday" / "year=2019" / "2019-11-15.parquet"
        if ref19.exists() and idays:
            check(pq.read_schema(lake / "zcyc_intraday" / "year=2024" / f"{idays[0]}.parquet").remove_metadata()
                  == pq.read_schema(ref19).remove_metadata(), "intraday schema 2024-11 == 2019-11-15")

        # ── bond_yields: working Saturday, weekday holiday, weekend-session Saturday ──────────────────────────────
        hist = "/history/engines/stock/markets/bonds/securities"
        for day in ("2018-06-09", "2018-06-12", "2026-09-19"):
            h = await c.get(hist, {"date": day, "limit": 1, "iss.only": "history.cursor"})
            REQ["check"] += 1
            total = cursor(h, "history")["TOTAL"]
            f = lake / "bond_yields" / f"year={day[:4]}" / f"{day}.parquet"
            n = read(f).num_rows if f.exists() else 0
            check(n == total and (total > 0) == f.exists(), f"yields {day}: rows {n} == history TOTAL {total}")
            if n:
                x = read(f)
                k = list(zip(x.column("secid").to_pylist(), x.column("boardid").to_pylist()))
                check(len(set(k)) == len(k) and set(x.column("tradedate").to_pylist()) == {dt.date.fromisoformat(day)}
                      and x.column("effectiveyield").null_count < n,
                      f"yields {day}: (secid, boardid) unique, one date, yields filled")
        check((lake / "bond_yields" / "year=2018" / "2018-06-09.parquet").exists(),
              "yields 2018-06-09 (working Saturday): a file")
        h5 = await c.get(hist, {"date": "2026-09-19", "limit": 1, "tradingsession": 5, "iss.only": "history.cursor"})
        REQ["check"] += 1
        check(cursor(h5, "history")["TOTAL"] > 0 and not (lake / "bond_yields" / "year=2026").exists(),
              f"2026-09-19: bonds traded in the weekend session (ts=5 TOTAL {cursor(h5, 'history')['TOTAL']}), "
              f"no yields, done without a file")
        ref17 = ROOT / "lake" / "bond_yields" / "year=2017" / "2017-12-25.parquet"
        y18 = lake / "bond_yields" / "year=2018" / "2018-06-09.parquet"
        if ref17.exists() and y18.exists():
            check(pq.read_schema(y18).remove_metadata() == pq.read_schema(ref17).remove_metadata(),
                  "yields schema 2018-06-09 == 2017-12-25")

    # ── monthendaccints 2013-11-30: the source's own shortfall is written with a note everywhere ─────────────────
    cnt = mea[0].p["count"]
    mf = lake / "monthendaccints" / "year=2013" / "2013-11-30.parquet"
    x = read(mf)
    sids = x.column("secid").to_pylist()
    meta = read_meta(mf)
    check(len(sids) == len(set(sids)) and set(x.column("tradedate").to_pylist()) == {dt.date(2013, 11, 30)},
          f"monthendaccints 2013-11-30: {x.num_rows} rows, unique secid, one date")
    if x.num_rows != cnt:
        want_note = f"rows {x.num_rows} != securities_count {cnt} (confirmed by a second fetch)"
        check(meta.get("notes") == [want_note] and json.loads(kv_notes.get("notes/monthendaccints/2013-11-30", "[]"))
              == [want_note] and t_notes.get("monthendaccints/2013-11-30") == want_note,
              f"monthendaccints 2013-11-30: shortfall {x.num_rows} of {cnt} noted in file metadata, kv and tasks.note")
    else:
        print("  (monthendaccints 2013-11-30: the source now answers all securities_count rows)")
        check(not meta.get("notes") and not kv_notes, "monthendaccints 2013-11-30: complete answer, no note")

    # ── idempotency: re-run finished tasks -> identical files (data, schema, metadata except fetched_at) ──────────
    targets = {("bondization", f"full/{snap}/2046"): lake / "bondization" / "block=amortizations" / "scope=full"
               / f"snapshot={snap}" / "2046.parquet",
               ("zcyc", "2018-06"): lake / "zcyc" / "block=securities" / "year=2018" / "2018-06.parquet",
               ("monthendaccints", "2013-11-30"): mf}
    before = {k: (read(f), read_meta(f)) for k, f in targets.items() if f.exists()}
    check(len(before) == len(targets), f"review3 idempotency: target files exist ({list(before)})")
    st = State(p.state / "tasks.sqlite")
    for (ds, key) in targets:
        st.requeue(ds, [key])
    st.close()
    await drain(REVIEW3_ROOT, ["bondization", "zcyc", "monthendaccints"])
    for k, (t1, m1) in before.items():
        t2, m2 = read(targets[k]), read_meta(targets[k])
        same_meta = {a: b for a, b in m1.items() if a != "fetched_at"} == {a: b for a, b in m2.items()
                                                                          if a != "fetched_at"}
        check(_same_file(t1, t2) and same_meta, f"idempotent re-run {k[0]} {k[1]}: identical file")
    st = State(p.state / "tasks.sqlite")
    again = st.kv_get("notes/monthendaccints/2013-11-30")
    st.close()
    check(again == meta.get("notes") or (not again and not meta.get("notes")),
          "monthendaccints 2013-11-30: the re-run keeps the same note")


def _same_file(a: pa.Table, b: pa.Table) -> bool:
    return a.schema.remove_metadata() == b.schema.remove_metadata() and a.equals(b)


async def review_live() -> None:
    """Reviewer's second live sample on its own root: other dates / instruments, edge cases, idempotent re-runs.
    ~65 requests."""
    print("\n== review: second live sample on", REVIEW_ROOT)
    if REVIEW_ROOT.exists():
        shutil.rmtree(REVIEW_ROOT)
    p = get_paths(REVIEW_ROOT)
    lake = p.lake
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
    # recent window (daily increment path, scope=recent) kept small: [D-2, D+5]
    rec = await plan("bondization", REVIEW_ROOT, mode="recent", recent_back=2, recent_ahead=5)
    sec_ids = ["RU000A10DBB8", "RU000A0JS4Z7", "SU46008RMFS7"]     # 587 coupons; 9 offers incl. '0000-00-00'; none
    await plan("bondization_sec", REVIEW_ROOT, secids=sec_ids)
    # 2024-04-27 working Saturday, 04-28 Sunday, 04-29..05-01 holidays / bridge days, across a month boundary
    await plan("zcyc", REVIEW_ROOT, start="2024-04-26", end="2024-05-01")
    await plan("zcyc_intraday", REVIEW_ROOT, start="2024-04-26", end="2024-05-01")
    await plan("bond_yields", REVIEW_ROOT, start="2018-01-08", end="2018-01-09")   # New Year holidays -> 1st day
    st = State(p.state / "offline.sqlite")
    async with Client("iss", rate=2) as c:
        idx = await REGISTRY["monthendaccints"].plan(Ctx(p, st, {"iss": c}))
        REQ["plan"] += 1
    st.close()
    mid = sorted(t.p["date"] for t in idx)[len(idx) // 2]
    await plan("monthendaccints", REVIEW_ROOT, dates=[mid])
    ds_all = ["bondization", "bondization_sec", "zcyc", "zcyc_intraday", "bond_yields", "monthendaccints"]
    await drain(REVIEW_ROOT, ds_all)
    st = State(p.state / "tasks.sqlite")
    bad = st.db.execute("SELECT dataset, key, status, error FROM tasks WHERE status != 'done'").fetchall()
    check(not bad, f"review: all tasks done ({[b[:3] + (str(b[3])[:200],) for b in bad]})")
    notes = st.db.execute("SELECT k, v FROM kv WHERE k LIKE 'notes/%'").fetchall()
    check(not notes, f"review: no anomaly notes ({notes[:3]})")
    st.close()

    async with Client("iss", rate=2) as c:
        # ── bondization scope=recent: rows == independent cursor TOTAL per block, dates inside [D-2, D+5] ──────
        t = rec[0]
        lo, hi = dt.date.fromisoformat(t.p["lo"]), dt.date.fromisoformat(t.p["hi"])
        doc = await c.get(BZ_PATH, {"limit": 1, "start": 0, "from": t.p["lo"], "till": t.p["hi"]})
        REQ["check"] += 1
        for b, col in (("coupons", "coupondate"), ("amortizations", "amortdate"), ("offers", "offerdate")):
            total = cursor(doc, b)["TOTAL"]
            f = lake / "bondization" / f"block={b}" / "scope=recent" / f"snapshot={today}" / "recent.parquet"
            n = read(f).num_rows if f.exists() else 0
            check(n == total, f"recent/{b}: rows {n} == cursor TOTAL {total}")
            if n:
                x = read(f)
                vals = x.column(col).to_pylist()
                check(all(v is not None and lo <= v <= hi for v in vals), f"recent/{b}: {col} inside {lo}..{hi}")
                rws = list(zip(*[x.column(k).to_pylist() for k in x.column_names]))
                check(len(set(rws)) == len(rws), f"recent/{b}: no duplicate rows")
        check(read(lake / "bondization" / "block=coupons" / "scope=recent" / f"snapshot={today}" / "recent.parquet")
              .num_rows > 100, "recent/coupons: more than one page (shared start across blocks)")

        # ── bondization_sec: rows == /securities/{secid}/bondization, > 100 rows in one answer, no-data secid ────
        for s in sec_ids:
            ref = await c.get(f"/securities/{s}/bondization", {"limit": "unlimited"})
            REQ["check"] += 1
            for b in ("coupons", "amortizations", "offers"):
                f = lake / "bondization_sec" / f"block={b}" / f"{s}.parquet"
                n = read(f).num_rows if f.exists() else 0
                check(n == len(ref[b]["data"]), f"sec {s}/{b}: rows {n} == /securities path {len(ref[b]['data'])}")
        check(read(lake / "bondization_sec" / "block=coupons" / "RU000A10DBB8.parquet").num_rows == 587,
              "sec RU000A10DBB8: all 587 coupons (limit=unlimited, > 100 rows)")
        o = read(lake / "bondization_sec" / "block=offers" / "RU000A0JS4Z7.parquet")
        check(o.num_rows == 9 and o.column("offerdate").null_count == 1,
              "sec RU000A0JS4Z7: 9 offers incl. the undated service row (offers have no cursor: cross-checked)")
        check(not list((lake / "bondization_sec").glob("*/SU46008RMFS7.parquet")),
              "sec SU46008RMFS7 (no schedule in ISS): done without files")
        m = read_meta(lake / "bondization_sec" / "block=offers" / "RU000A0JS4Z7.parquet")
        check(m.get("rows_statistics") == 9 and m.get("rows_securities") == 9, f"sec: both path counts in metadata")

        # ── zcyc + intraday around the 2024-04-27 working Saturday and the May holidays ──────────────────────
        z = lake / "zcyc"
        prm = concat_files(z / "block=params", "*/2024-0[45].parquet")
        yy = concat_files(z / "block=yearyields", "*/2024-0[45].parquet")
        pdays = sorted(prm.column("tradedate").to_pylist())
        check(dt.date(2024, 4, 27) in pdays and dt.date(2024, 4, 28) not in pdays,
              f"zcyc: working Saturday 04-27 has a curve, Sunday 04-28 not ({pdays})")
        check(len(pdays) == len(set(pdays)) and yy.num_rows == 11 * len(pdays), "zcyc 2024-04/05: 1 params + 11 "
                                                                                "yearyields per curve day")
        pr = {r["tradedate"]: r for r in prm.to_pylist()}
        dev = max(abs(gcurve_yield(pr[r["tradedate"]], r["period"]) - r["value"]) for r in yy.to_pylist())
        check(dev < 0.01, f"zcyc 2024-04/05: formula reproduces yearyields (max dev {dev:.5f})")
        idays = sorted(dt.date.fromisoformat(f.stem) for f in (lake / "zcyc_intraday").glob("year=2024/*.parquet"))
        check(idays == pdays, f"intraday files on exactly the EOD curve days ({idays})")
        for day in idays:
            x, e = read(lake / "zcyc_intraday" / "year=2024" / f"{day}.parquet"), pr.get(day)
            last = x.slice(x.num_rows - 1).to_pylist()[0]
            check(e is not None and last["tradetime"] == e["tradetime"]
                  and all(abs(last[k] - e[k]) < 1e-9 for k in G_COLS)
                  and set(x.column("tradedate").to_pylist()) == {day}, f"intraday {day}: last row == EOD params")

        # ── bond_yields across New Year holidays 2018 ─────────────────────────────────────────────────────────
        for day in ("2018-01-08", "2018-01-09"):
            h = await c.get("/history/engines/stock/markets/bonds/securities",
                            {"date": day, "limit": 1, "iss.only": "history.cursor"})
            REQ["check"] += 1
            total = cursor(h, "history")["TOTAL"]
            f = lake / "bond_yields" / "year=2018" / f"{day}.parquet"
            n = read(f).num_rows if f.exists() else 0
            check(n == total and (total == 0) == (not f.exists()), f"yields {day}: rows {n} == history TOTAL {total}")
        y18 = lake / "bond_yields" / "year=2018"
        files = sorted(y18.glob("*.parquet"))
        check(bool(files), "yields: at least one trading day in the sample")
        ref17 = ROOT / "lake" / "bond_yields" / "year=2017" / "2017-12-25.parquet"
        for f in files:
            if ref17.exists():          # the reference comes from the main part (absent when it is not run)
                check(pq.read_schema(f).remove_metadata() == pq.read_schema(ref17).remove_metadata(),
                      f"yields {f.stem}: same schema as 2017-12-25 (names and types)")
        # schema stability over years for the curve sets (2014 / 2019 samples come from the main root)
        for rel, ref in (("zcyc/block=securities/year=2024/2024-04.parquet",
                          "zcyc/block=securities/year=2014/2014-01.parquet"),
                         ("zcyc/block=params/year=2024/2024-04.parquet", "zcyc/block=params/year=2014/2014-01.parquet"),
                         ("zcyc_intraday/year=2024/2024-04-26.parquet", "zcyc_intraday/year=2019/2019-11-15.parquet")):
            if (ROOT / "lake" / ref).exists():
                check(pq.read_schema(lake / rel).remove_metadata()
                      == pq.read_schema(ROOT / "lake" / ref).remove_metadata(),
                      f"schema {rel.split('/')[0]} {rel.split('/')[-1]} == {ref.split('/')[-1]}")

        # ── monthendaccints, a middle date of the index ─────────────────────────────────────────────────────
        cnt = next(t.p["count"] for t in idx if t.p["date"] == mid)
        mf = lake / "monthendaccints" / f"year={mid[:4]}" / f"{mid}.parquet"
        x = read(mf)
        check(x.num_rows == cnt and set(x.column("tradedate").to_pylist()) == {dt.date.fromisoformat(mid)}
              and len(set(x.column("secid").to_pylist())) == x.num_rows,
              f"monthendaccints {mid}: rows {x.num_rows} == securities_count {cnt}, one date, unique secid")

    # ── idempotency: re-run finished tasks -> identical files (data, schema, metadata except fetched_at) ──────
    targets = {("zcyc_intraday", "2024-04-26"): lake / "zcyc_intraday" / "year=2024" / "2024-04-26.parquet",
               ("monthendaccints", mid): mf,
               ("bondization_sec", "RU000A0JS4Z7"): lake / "bondization_sec" / "block=coupons" / "RU000A0JS4Z7.parquet"}
    before = {k: (read(f), read_meta(f)) for k, f in targets.items() if f.exists()}
    check(len(before) == len(targets), f"idempotency: all target files exist ({list(before)})")
    st = State(p.state / "tasks.sqlite")
    for (ds, key) in targets:
        st.requeue(ds, [key])
    st.close()
    await drain(REVIEW_ROOT, ["zcyc_intraday", "monthendaccints", "bondization_sec"])
    for k, (t1, m1) in before.items():
        f = targets[k]
        t2, m2 = read(f), read_meta(f)
        same_meta = {a: b for a, b in m1.items() if a != "fetched_at"} == {a: b for a, b in m2.items()
                                                                          if a != "fetched_at"}
        check(_same_file(t1, t2) and same_meta, f"idempotent re-run {k[0]} {k[1]}: identical file")


def concat_files(d: Path, pattern: str) -> pa.Table:
    return pa.concat_tables([read(f).replace_schema_metadata(None) for f in sorted(d.glob(pattern))])


async def main_live(p) -> None:
    """The implementer's live sample on ROOT."""
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
    snap = today.isoformat()

    # ── plan a small sample of every dataset ──────────────────────────────────────────────────────────────────────
    st = State(p.state / "tasks.sqlite")
    st.add([REGISTRY["listing"].task("state/bonds", 0, engine="state", market="bonds")])
    st.close()
    await plan("bondization", windows=["le1999", "2001"])
    await plan("zcyc", start="2026-09-21", end="2026-09-25")
    await plan("zcyc", start="2014-01-06", end="2014-01-08")
    await plan("zcyc", start="2022-02-25", end="2022-03-01")          # stock market closed 2022-02-28 ... 03-18
    await plan("zcyc_intraday", start="2022-02-28", end="2022-02-28")
    await plan("zcyc_intraday", start="2019-11-15", end="2019-11-17")
    await plan("zcyc_intraday", start="2026-09-25", end="2026-09-25")
    mea = await plan("monthendaccints", dates=["2007-09-30", "2026-05-31"])
    await plan("bond_yields", start="2017-12-24", end="2017-12-25")
    await drain(ROOT, DATASETS)
    # per-security bondization: listing(state) minus the partial snapshot (windows le1999 + 2001), first 3
    sec = await plan("bondization_sec", snapshot=snap, allow_partial=True, limit=3)
    await drain(ROOT, ["bondization_sec"])

    st = State(p.state / "tasks.sqlite")
    bad = st.db.execute("SELECT dataset, key, status, error FROM tasks WHERE status != 'done'").fetchall()
    print("\n== queue")
    for r in st.summary():
        print("  ", r)
    check(not bad, f"all tasks done ({[b[:3] + (str(b[3])[:200],) for b in bad]})")
    notes = st.db.execute("SELECT k, v FROM kv WHERE k LIKE 'notes/%'").fetchall()
    check(not notes, f"no anomaly notes on the clean sample ({notes[:3]})")
    st.close()
    lake = p.lake

    async with Client("iss", rate=2) as c:
        # ── bondization (market-wide windows) ─────────────────────────────────────────────────────────────────────
        print("\n== bondization")
        base = lambda b: lake / "bondization" / f"block={b}" / "scope=full" / f"snapshot={snap}"   # noqa: E731
        for win, lo, hi in (("le1999", None, "1999-12-31"), ("2001", "2001-01-01", "2001-12-31")):
            doc = await c.get(BZ_PATH, {"limit": 1, "start": 0, "from": lo, "till": hi})
            REQ["check"] += 1
            for b, col in (("coupons", "coupondate"), ("amortizations", "amortdate"), ("offers", "offerdate")):
                total = cursor(doc, b)["TOTAL"]
                f = base(b) / f"{win}.parquet"
                if total == 0:
                    check(not f.exists(), f"{win}/{b}: TOTAL 0 -> no file")
                    continue
                t = read(f)
                check(t.num_rows == total, f"{win}/{b}: rows {t.num_rows} == cursor TOTAL {total}")
                rows = list(zip(*[t.column(x).to_pylist() for x in t.column_names]))
                check(len(set(rows)) == len(rows), f"{win}/{b}: no duplicate rows")
                check(t.schema.field(col).type == pa.date32(), f"{win}/{b}: {col} is date32")
                check(t.schema.field("secid").type == pa.string(), f"{win}/{b}: secid is string")
                vals = t.column(col).to_pylist()
                hi_d = dt.date.fromisoformat(hi)
                lo_d = dt.date.fromisoformat(lo) if lo else dt.date.min
                check(all(v is None or lo_d <= v <= hi_d for v in vals), f"{win}/{b}: {col} inside the window")
                if win == "2001":
                    check(all(v is not None for v in vals), f"{win}/{b}: no undated rows outside the head window")
                if b == "offers" and win == "le1999":
                    check(sum(v is None for v in vals) > 0, "le1999/offers: holds the '0000-00-00' offers")
                if b == "coupons":
                    check(t.schema.field("value").type == pa.float64(), f"{win}/{b}: value is float64")

        # ── bondization_sec ──────────────────────────────────────────────────────────────────────────────────────
        print("\n== bondization_sec")
        check(len(sec) == 3, f"3 missing secids planned: {[t.key for t in sec]}")
        have = set()
        for b in ("coupons", "amortizations", "offers"):
            for f in base(b).glob("*.parquet"):
                have |= set(read(f).column("secid").to_pylist())
        listed = set(read(lake / "listing" / "engine=state" / "market=bonds" / "listing.parquet")
                     .column("secid").to_pylist())
        check(len(listed) > 800, f"state bond listing collected ({len(listed)} secids)")
        written = 0
        for t in sec:
            s = t.key
            check(s in listed and s not in have, f"{s}: listed and absent from the snapshot")
            ref = await c.get(f"/securities/{s}/bondization", {"limit": "unlimited"})
            REQ["check"] += 1
            for b in ("coupons", "amortizations", "offers"):
                f = lake / "bondization_sec" / f"block={b}" / f"{s}.parquet"
                n_ref = len(ref[b]["data"])
                n = read(f).num_rows if f.exists() else 0
                written += n
                check(n == n_ref, f"{s}/{b}: rows {n} == /securities/{{secid}}/bondization {n_ref}")
                if n:
                    check(set(read(f).column("secid").to_pylist()) == {s}, f"{s}/{b}: only its own secid")
        check(written > 0, f"per-security rows were written ({written})")

        # ── zcyc EOD ─────────────────────────────────────────────────────────────────────────────────────────────
        print("\n== zcyc")
        for ym, lo, hi in (("2026-09", "2026-09-21", "2026-09-25"), ("2014-01", "2014-01-06", "2014-01-08")):
            y = ym[:4]
            prm = read(lake / "zcyc" / "block=params" / f"year={y}" / f"{ym}.parquet")
            yy = read(lake / "zcyc" / "block=yearyields" / f"year={y}" / f"{ym}.parquet")
            sc = read(lake / "zcyc" / "block=securities" / f"year={y}" / f"{ym}.parquet")
            md = read(lake / "zcyc" / "block=maxdates" / f"year={y}" / f"{ym}.parquet")
            dates = prm.column("tradedate").to_pylist()
            lo_d, hi_d = dt.date.fromisoformat(lo), dt.date.fromisoformat(hi)
            check(len(dates) == len(set(dates)) and len(dates) >= 2, f"{ym}: one params row per day ({len(dates)})")
            check(all(lo_d <= d <= hi_d for d in dates), f"{ym}: params dates inside {lo}..{hi}")
            check(yy.num_rows == 11 * len(dates), f"{ym}: yearyields {yy.num_rows} == 11 x {len(dates)}")
            check(set(sc.column("tradedate").to_pylist()) == set(dates), f"{ym}: securities for every day")
            check(md.num_rows == len(dates), f"{ym}: maxdates one row per day")
            check(prm.schema.field("b1").type == pa.float64() and prm.schema.field("tradetime").type == pa.string(),
                  f"{ym}: types b1 float64, tradetime string")
            pr = {r["tradedate"]: r for r in prm.to_pylist()}
            dev = max(abs(gcurve_yield(pr[r["tradedate"]], r["period"]) - r["value"]) for r in yy.to_pylist())
            check(dev < 0.01, f"{ym}: G(t) formula reproduces yearyields (max dev {dev:.5f})")
        eod = {r["tradedate"]: r for r in read(lake / "zcyc" / "block=params" / "year=2026" / "2026-09.parquet")
               .to_pylist()}
        # closure days: a maxdates row, no curve -> tasks done, maxdates kept, no params rows, listed in metadata
        z = lake / "zcyc"
        prm = read(z / "block=params" / "year=2022" / "2022-02.parquet")
        md = read(z / "block=maxdates" / "year=2022" / "2022-02.parquet")
        check(prm.column("tradedate").to_pylist() == [dt.date(2022, 2, 25)], "2022-02: params only for 02-25")
        check(sorted(md.column("tradedate").to_pylist()) == [dt.date(2022, 2, 25), dt.date(2022, 2, 28)],
              "2022-02: maxdates for 02-25 and the closure day 02-28")
        meta = read_meta(z / "block=maxdates" / "year=2022" / "2022-02.parquet")
        check(meta.get("days_without_curve") == ["2022-02-28"], f"2022-02: days_without_curve {meta.get('days_without_curve')}")
        check(not (z / "block=params" / "year=2022" / "2022-03.parquet").exists()
              and read(z / "block=maxdates" / "year=2022" / "2022-03.parquet").num_rows == 1,
              "2022-03 (only 03-01, closed): no params file, one maxdates row")
        check(not (lake / "zcyc_intraday" / "year=2022" / "2022-02-28.parquet").exists(),
              "zcyc_intraday 2022-02-28 (closed): done without a file")

        # ── zcyc intraday ────────────────────────────────────────────────────────────────────────────────────────
        print("\n== zcyc_intraday")
        d0 = lake / "zcyc_intraday"
        t = read(d0 / "year=2019" / "2019-11-15.parquet")
        check(t.num_rows > 1000, f"2019-11-15 (first day): {t.num_rows} rows")
        check(set(t.column("tradedate").to_pylist()) == {dt.date(2019, 11, 15)}, "2019-11-15: only its date")
        check(not (d0 / "year=2019" / "2019-11-16.parquet").exists()
              and not (d0 / "year=2019" / "2019-11-17.parquet").exists(), "weekend: no files")
        t = read(d0 / "year=2026" / "2026-09-25.parquet")
        last = t.slice(t.num_rows - 1).to_pylist()[0]
        e = eod[dt.date(2026, 9, 25)]
        check(t.num_rows > 10000, f"2026-09-25: {t.num_rows} rows in one answer")
        check(last["tradetime"] == e["tradetime"] and all(abs(last[k] - e[k]) < 1e-9 for k in G_COLS),
              "2026-09-25: last intraday row == zcyc EOD params (cross-dataset)")
        tt = t.column("tradetime").to_pylist()
        check(all(a <= b for a, b in zip(tt, tt[1:])), "2026-09-25: tradetime ascending")

        # ── monthendaccints ──────────────────────────────────────────────────────────────────────────────────────
        print("\n== monthendaccints")
        for task in mea:
            ds, cnt = task.p["date"], task.p["count"]
            t = read(lake / "monthendaccints" / f"year={ds[:4]}" / f"{ds}.parquet")
            check(t.num_rows == cnt, f"{ds}: rows {t.num_rows} == index securities_count {cnt}")
            check(set(t.column("tradedate").to_pylist()) == {dt.date.fromisoformat(ds)}, f"{ds}: only its date")
            sids = t.column("secid").to_pylist()
            check(len(sids) == len(set(sids)), f"{ds}: secid unique")
            check(t.schema.field("accint").type == pa.float64(), f"{ds}: accint float64")

        # ── bond_yields ──────────────────────────────────────────────────────────────────────────────────────────
        print("\n== bond_yields")
        d0 = lake / "bond_yields" / "year=2017"
        check(not (d0 / "2017-12-24.parquet").exists(), "2017-12-24 (Sunday): no file")
        t = read(d0 / "2017-12-25.parquet")
        h = await c.get("/history/engines/stock/markets/bonds/securities",
                        {"date": "2017-12-25", "limit": 1, "iss.only": "history.cursor"})
        REQ["check"] += 1
        total = cursor(h, "history")["TOTAL"]
        check(t.num_rows == total, f"2017-12-25: rows {t.num_rows} == history TOTAL {total}")
        keys = list(zip(t.column("secid").to_pylist(), t.column("boardid").to_pylist()))
        check(len(keys) == len(set(keys)), "2017-12-25: (secid, boardid) unique")
        check(set(t.column("tradedate").to_pylist()) == {dt.date(2017, 12, 25)}, "2017-12-25: only its date")
        check(t.schema.field("effectiveyield").type == pa.float64()
              and t.schema.field("zcycmoment").type == pa.timestamp("ms")
              and t.schema.field("zspreadbp").type == pa.int64(), "types effectiveyield/zcycmoment/zspreadbp")
        check(t.column("effectiveyield").null_count < t.num_rows, "2017-12-25: yields are filled")



async def main() -> None:
    setup_logging(None, logging.WARNING)
    if "main" in PARTS and ROOT.exists():
        shutil.rmtree(ROOT)
    for sub in ("offline", "offline_review", "offline_review2", "offline_review3"):   # offline checks start clean
        shutil.rmtree(ROOT / sub, ignore_errors=True)
    (ROOT / "state" / "offline.sqlite").unlink(missing_ok=True)
    p = get_paths(ROOT)
    await offline(p)
    await offline_review3()
    if "main" in PARTS:
        await main_live(p)
    if "review" in PARTS:
        await review_live()
    if "review2" in PARTS:
        await review2_live()
    if "review3" in PARTS:
        await review3_live()

    runreq = 0
    for part, r in (("main", ROOT), ("review", REVIEW_ROOT), ("review2", REVIEW2_ROOT), ("review3", REVIEW3_ROOT)):
        if part not in PARTS:
            continue
        st = State(get_paths(r).state / "tasks.sqlite")
        runreq += st.db.execute("SELECT coalesce(sum(requests),0) FROM tasks").fetchone()[0]
        st.close()
    print(f"\nrequests: plan {REQ['plan']}, tasks {runreq}, checks {REQ['check']} -> {sum(REQ.values()) + runreq}")
    cpu = time.process_time()
    print(f"CPU: {cpu:.1f} s of process time (import + offline + live + checks) = "
          f"{1000 * cpu / max(sum(REQ.values()) + runreq, 1):.0f} ms per request")


if __name__ == "__main__":
    asyncio.run(main())
    print("\nRESULT:", "PASS" if not FAIL else f"FAIL ({len(FAIL)})")
    for f in FAIL:
        print("  -", f)
    sys.exit(1 if FAIL else 0)
