"""Live test of moexdata/datasets/algopack.py (algopack, futoi, futoi_recent, netflow2). Exit code 0 = pass.

    python moex_data/tests/test_algopack.py [--root DIR]
                                            [--only guards,algopack,futoi,netflow2,offline,review,review_futoi,
                                                    review2_offline,review2,review3_offline,review3]

DIR (default: a fresh temp dir) gets scratch roots; the roots of the sections that run are wiped first: DIR/main
(planned through the Python API with 2 req/s clients, run through the real CLI runner), DIR/planonly (planning checks
only, never run), DIR/guard (token guard: one runner pass with a fake MOEX_TOKEN value in the subprocess environment,
then the real one), DIR/offline (fake servers, no network: AlgoPack paging faults, empty-day checks, netflow2 walk,
plan options), DIR/review (extra AlgoPack edge cases: first day of history, empty days, weekend sessions,
schemas across years, idempotent re-runs; runner in-process, CPU per request measured), DIR/review_futoi (futoi
first month of history and weekend rows, netflow2 walk until an empty answer), DIR/review2_offline (second review, no
network: traded Saturdays probed, verify window independent of `start`, stall warning, futoi hosts metadata),
DIR/review2 (second review, live: schemas of all 14 datasets in 2021/2024/2025, traded Saturday 2024-04-27, empty
days of several kinds, 2-page hi2, first fx day, fx 2024-06-13 vs CETS, weekend alerts, idempotent re-runs, plan
cost, futoi br 2021-02 / usdrubf 2022-12, netflow2 Si), DIR/review3_offline (third review, no network: futoi cap
scenarios, plan error isolation, AlgoPack page repeat detection, marker='denied' token probe) and DIR/review3 (third
review, live: fo/orderstats weekend sessions, futoi cap confirmation, date boundary handling).
NEVER point it at the production root.
Cost: ~320 requests (apim ~230, iss ~90) at <= 2 requests/s, about 3-4 minutes. Needs MOEX_TOKEN (apim).
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from moexdata.blocks import block_table, cursor, rows
from moexdata.config import paths as get_paths
from moexdata.datasets import REGISTRY, Ctx
from moexdata.datasets.algopack import (ANON_LAG, EXPECTED_COLUMNS, FUTOI_CAP, FUTOI_GAP_DAYS, FUTOI_KEY,
                                        STALL_DAYS, WORKING_WEEKEND_DAYS, TokenRejected, _date_hi, _futoi_walk,
                                        algopack_priority, check_grant, dup_count, futoi_range, may_trade,
                                        token_guard, NotGranted)
from moexdata.datasets.base import IncompleteData, RetryLater, today_msk
from moexdata.http import AccessDenied, Client, TransientError
from moexdata.http import TokenRejected as HttpTokenRejected
from moexdata.runner import run_lane
from moexdata.state import State, Task
from moexdata.store import read_meta, write_parquet

FAILS: list[str] = []
LAST_PLAN: dict = {}          # requests / plan_errors / keys of the last plan() call (review2 checks plan costs)


def check(cond: bool, msg: str) -> bool:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)
    return bool(cond)


def cli(root: Path, *args: str, env: dict | None = None) -> str:
    cmd = [sys.executable, "-m", "moexdata", "--root", str(root), *args]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**os.environ, **env} if env else None)
    out = (r.stdout or "") + (r.stderr or "")
    tail = "\n".join(out.strip().splitlines()[-6:])
    print(f"$ moexdata {' '.join(args)}\n{tail}")
    if r.returncode != 0:
        raise SystemExit(f"CLI failed ({r.returncode}): {' '.join(args)}")
    return out


def plan(root: Path, dataset: str, **opts) -> int:
    """Same as `moexdata --root R plan <dataset> -o k=v`, but with 2 req/s clients (polite testing)."""
    async def go():
        p = get_paths(root)
        st = State(p.state / "tasks.sqlite")
        clients = {"iss": Client("iss", rate=2), "apim": Client("apim", rate=2)}
        ctx = Ctx(p, st, clients)
        try:
            ts = await REGISTRY[dataset].plan(ctx, **opts)
            new = st.add(ts)
        finally:
            for c in clients.values():
                await c.aclose()
            st.close()
        print(f"plan {dataset} {opts}: {len(ts)} tasks, {new} new, {ctx.requests} requests, "
              f"notes {ctx.extra.get('plan_errors', [])}")
        LAST_PLAN.clear()
        LAST_PLAN.update(requests=ctx.requests, notes=list(ctx.extra.get("plan_errors", [])), keys=[t.key for t in ts])
        return len(ts)
    return asyncio.run(go())


def tasks(root: Path, dataset: str) -> dict[str, tuple]:
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    try:
        return {k: (s, n, e, json.loads(p), pr) for k, s, n, e, p, pr in db.execute(
            "SELECT key, status, rows, error, params, priority FROM tasks WHERE dataset=?", (dataset,))}
    finally:
        db.close()


def lake(root: Path, *parts: str) -> Path:
    return root.joinpath("lake", *parts)


async def direct(host: str, path: str, params: dict) -> dict:
    async with Client(host, rate=2) as c:
        return await c.get(path, params)


def check_algopack_file(f: Path, m: str, ds: str, date: str) -> pa.Table:
    t = pq.read_table(f)
    meta = read_meta(f)
    d = dt.date.fromisoformat(date)
    check(t.num_rows > 0 and meta["rows"] == t.num_rows == meta["total"],
          f"{m}/{ds}/{date}: rows {t.num_rows} == meta rows {meta['rows']} == cursor TOTAL {meta['total']}")
    check(set(t.column("tradedate").to_pylist()) == {d}, f"{m}/{ds}/{date}: every tradedate == {date}")
    check(t.schema.field("tradedate").type == pa.date32() and t.schema.field("tradetime").type == pa.string()
          and t.schema.field("systime").type == pa.timestamp("ms") and t.schema.field("secid").type == pa.string(),
          f"{m}/{ds}: types tradedate=date32 tradetime=string systime=timestamp[ms] secid=string")
    keys = {"hi2": ("tradetime", "secid", "metric"), "alerts": None}.get(ds, ("tradetime", "secid"))
    check(dup_count(t, keys) == 0, f"{m}/{ds}/{date}: key {keys or 'whole row'} unique")
    tt = t.column("tradetime").to_pylist()
    check(all(len(x) == 8 and x[2] == ":" and x[5] == ":" for x in tt), f"{m}/{ds}: tradetime is HH:MM:SS")
    if ds in ("tradestats", "obstats", "orderstats"):
        check(all(int(x[3:5]) % 5 == 0 and x[6:] == "00" for x in tt), f"{m}/{ds}/{date}: 5-minute grid")
    check(all(c == c.lower() for c in t.column_names), f"{m}/{ds}: column names lower-case")
    return t


def test_algopack(root: Path, planonly: Path) -> None:
    print("\n== algopack ==")
    plan(root, "algopack", markets=["fx"], datasets=["tradestats", "obstats"], start="2026-09-20", end="2026-09-22")
    plan(root, "algopack", markets=["eq", "fo"], datasets=["hi2", "alerts"], start="2026-09-22", end="2026-09-22")
    ts = tasks(root, "algopack")
    check(len(ts) == 10, f"10 tasks planned ({len(ts)})")
    pr = {k: v[4] for k, v in ts.items()}
    check(pr["eq/hi2/2026-09-22"] < pr["fx/tradestats/2026-09-22"] < pr["fo/hi2/2026-09-22"],
          "priority: eq (phase 1) < fx (phase 4) < fo (phase 5)")
    check(pr["fx/tradestats/2026-09-22"] < pr["fx/tradestats/2026-09-21"], "priority: newest date first")
    cli(root, "run", "--lane", "apim", "--apim-rate", "2", "--workers", "2", "--dataset", "algopack")
    ts = tasks(root, "algopack")
    check(all(v[0] == "done" for v in ts.values()), f"all algopack tasks done {[(k, v[0], v[2]) for k, v in ts.items() if v[0] != 'done']}")
    # Sunday: no fx trading -> task done with 0 rows and no file
    for ds in ("tradestats", "obstats"):
        check(ts[f"fx/{ds}/2026-09-20"][1] == 0, f"fx/{ds}/2026-09-20 (Sunday) done with 0 rows")
        check(not lake(root, "algopack", "market=fx", f"dataset={ds}", "year=2026", "2026-09-20.parquet").exists(),
              f"fx/{ds}/2026-09-20: no empty file")
    tabs = {}
    for m, ds, date in [("fx", "tradestats", "2026-09-21"), ("fx", "tradestats", "2026-09-22"),
                        ("fx", "obstats", "2026-09-21"), ("fx", "obstats", "2026-09-22"),
                        ("eq", "hi2", "2026-09-22"), ("eq", "alerts", "2026-09-22"),
                        ("fo", "hi2", "2026-09-22"), ("fo", "alerts", "2026-09-22")]:
        f = lake(root, "algopack", f"market={m}", f"dataset={ds}", "year=2026", f"{date}.parquet")
        check(f.exists(), f"file {f.relative_to(root)}")
        if f.exists():
            tabs[(m, ds, date)] = check_algopack_file(f, m, ds, date)
            check(ts[f"{m}/{ds}/{date}"][1] == tabs[(m, ds, date)].num_rows, f"{m}/{ds}/{date}: task rows == file rows")
    t = tabs.get(("fx", "obstats", "2026-09-22"))
    check(t is not None and t.num_rows > 1000, "fx/obstats/2026-09-22 spans more than one 1000-row page")
    for m in ("eq", "fo"):
        t = tabs.get((m, "hi2", "2026-09-22"))
        if t is not None:
            n_sec = len(set(t.column("secid").to_pylist()))
            check(len(set(t.column("metric").to_pylist())) == 11 and t.num_rows == 11 * n_sec,
                  f"{m}/hi2: 11 metrics x {n_sec} secids == {t.num_rows} rows")
    t = tabs.get(("fo", "alerts", "2026-09-22"))
    check(t is not None and "asset_code" in t.column_names, "fo/alerts has asset_code")
    # cross-source: sum of AlgoPack trades of CNYRUB_TOM == ISS daily history NUMTRADES on CETS
    t = tabs.get(("fx", "tradestats", "2026-09-22"))
    if t is not None:
        cny = t.filter(pc.equal(t.column("secid"), "CNYRUB_TOM"))
        s = pc.sum(cny.column("trades")).as_py()
        doc = asyncio.run(direct("iss", "/history/engines/currency/markets/selt/boards/CETS/securities/CNYRUB_TOM",
                                 {"from": "2026-09-22", "till": "2026-09-22"}))
        h = rows(doc, "history")
        n = h[0].get("NUMTRADES") if h else None
        check(s == n, f"fx/tradestats CNYRUB_TOM 2026-09-22: sum(trades) {s} == ISS history CETS NUMTRADES {n}")
    # verify: unchanged TOTALs -> nothing requeued; a wrong row count -> requeued, then re-run fixes it
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    with db:
        db.execute("UPDATE tasks SET rows=rows-1 WHERE dataset='algopack' AND key='fx/tradestats/2026-09-22'")
    db.close()
    plan(root, "algopack", markets=["fx"], datasets=["tradestats", "obstats"], start="2026-09-20", end="2026-09-22",
         verify_days=3)
    ts = tasks(root, "algopack")
    check(ts["fx/tradestats/2026-09-22"][0] == "pending", "verify: task with a TOTAL mismatch requeued")
    check(sum(v[0] == "pending" for v in ts.values()) == 1, "verify: the other done tasks stay done")
    cli(root, "run", "--lane", "apim", "--apim-rate", "2", "--workers", "1", "--dataset", "algopack")
    ts = tasks(root, "algopack")
    check(ts["fx/tradestats/2026-09-22"][0] == "done" and ts["fx/tradestats/2026-09-22"][1] == tabs[
        ("fx", "tradestats", "2026-09-22")].num_rows, "verify: re-run restored the row count")
    # fo/orderstats publication lag: planned up to data.dates.till only (plan-only root)
    start = (today_msk() - dt.timedelta(days=12)).isoformat()
    plan(planonly, "algopack", markets=["fo"], datasets=["orderstats"], start=start)
    doc = asyncio.run(direct("apim", "/datashop/algopack/fo/orderstats", {"date": "2019-01-01", "iss.only": "data.dates"}))
    till = dt.date.fromisoformat(rows(doc, "data.dates")[0]["till"])
    planned = sorted(dt.date.fromisoformat(v[3]["date"]) for v in tasks(planonly, "algopack").values())
    yday = today_msk() - dt.timedelta(days=1)
    check(bool(planned) and planned[-1] == min(till, yday),
          f"fo/orderstats planned up to min(data.dates.till {till}, yesterday {yday}): last {planned[-1] if planned else None}")


def test_futoi(root: Path, planonly: Path) -> None:
    print("\n== futoi ==")
    plan(root, "futoi", tickers=["si", "usdrubf"], start="2024-03", end="2024-03")
    ts = tasks(root, "futoi")
    check(sorted(ts) == ["si/2024-03", "usdrubf/2024-03"], f"futoi tasks {sorted(ts)}")
    cli(root, "run", "--lane", "iss", "--rate", "2", "--apim-rate", "2", "--workers", "2", "--dataset", "futoi")
    ts = tasks(root, "futoi")
    check(all(v[0] == "done" for v in ts.values()), f"futoi tasks done {[(k, v[0], v[2]) for k, v in ts.items()]}")
    for tk in ("si", "usdrubf"):
        f = lake(root, "futoi", f"ticker={tk}", "year=2024", "2024-03.parquet")
        check(f.exists(), f"file {f.relative_to(root)}")
        if not f.exists():
            continue
        t = pq.read_table(f)
        meta = read_meta(f)
        check(meta["hosts"] == ["iss"], f"futoi {tk}: fetched anonymously (hosts {meta['hosts']})")
        d = t.column("tradedate").to_pylist()
        check(min(d) >= dt.date(2024, 3, 1) and max(d) <= dt.date(2024, 3, 31), f"futoi {tk}: dates inside 2024-03")
        check(dup_count(t, FUTOI_KEY) == 0, f"futoi {tk}: {FUTOI_KEY} unique")
        check(set(t.column("clgroup").to_pylist()) <= {"FIZ", "YUR"}, f"futoi {tk}: clgroup in FIZ/YUR")
        check({str(x).lower() for x in t.column("ticker").to_pylist()} == {tk}, f"futoi {tk}: ticker column")
        check(t.schema.field("pos").type == pa.int64() and t.schema.field("systime").type == pa.timestamp("ms"),
              f"futoi {tk}: pos int64, systime timestamp")
        keys = list(zip(*[t.column(c).to_pylist() for c in FUTOI_KEY]))
        check(keys == sorted(keys), f"futoi {tk}: sorted ascending by time")
        check(t.num_rows > 1000, f"futoi {tk}: month needed several windows ({t.num_rows} rows)")
        if tk == "si":
            # days at window edges: count == a direct one-day request
            for day in ("2024-03-01", "2024-03-27"):
                doc = asyncio.run(direct("iss", "/analyticalproducts/futoi/securities/si", {"from": day, "till": day}))
                n = len(doc["futoi"]["data"])
                k = sum(1 for x in d if x.isoformat() == day)
                check(n == k and n > 0, f"futoi si {day}: {k} rows in the month file == {n} rows of a one-day request")
    # futoi_recent: the current month through apim
    print("\n== futoi_recent ==")
    plan(root, "futoi_recent", tickers=["si"])
    ts = tasks(root, "futoi_recent")
    yday = today_msk() - dt.timedelta(days=1)
    cutoff = today_msk() - dt.timedelta(days=ANON_LAG)
    exp = sorted({f"si/{d.year:04d}-{d.month:02d}" for d in (cutoff + dt.timedelta(days=1), yday)})
    check(sorted(ts) == exp, f"futoi_recent tasks {sorted(ts)} == {exp}")
    check(all(v[4] < 5.001e9 for v in ts.values()), "futoi_recent priority at the start of phase 5")
    cli(root, "run", "--lane", "apim", "--apim-rate", "2", "--workers", "1", "--dataset", "futoi_recent")
    ts = tasks(root, "futoi_recent")
    check(all(v[0] == "done" for v in ts.values()), f"futoi_recent done {[(k, v[0], v[2]) for k, v in ts.items()]}")
    f = lake(root, "futoi", "ticker=si", f"year={yday.year}", f"{yday.year:04d}-{yday.month:02d}.parquet")
    check(f.exists(), f"file {f.relative_to(root)}")
    if f.exists():
        t = pq.read_table(f)
        meta = read_meta(f)
        check(meta["hosts"] == ["apim"] and meta["till"] == yday.isoformat(),
              f"futoi_recent: hosts {meta['hosts']} till {meta['till']} (yesterday {yday})")
        d = t.column("tradedate").to_pylist()
        check(max(d) <= yday and min(d) >= yday.replace(day=1), "futoi_recent: dates inside the month up to yesterday")
        check(dup_count(t, FUTOI_KEY) == 0, f"futoi_recent: {FUTOI_KEY} unique")
        print(f"  info: snapshots with two versions this month: {meta.get('versions')}")
        per_day = {}
        for x in d:
            per_day[x] = per_day.get(x, 0) + 1
        # the last day and the fullest day (a day with two snapshot versions if the month has one) vs one-day requests
        for day in sorted({max(d), max(per_day, key=per_day.get)}):
            doc = asyncio.run(direct("apim", "/analyticalproducts/futoi/securities/si",
                                     {"from": day.isoformat(), "till": day.isoformat()}))
            n = len(doc["futoi"]["data"])
            check(n == per_day[day] and n > 0, f"futoi_recent si {day}: file rows {per_day[day]} == one-day request {n}")
    plan(root, "futoi_recent", tickers=["si"])
    ts = tasks(root, "futoi_recent")
    check(all(v[0] == "done" for v in ts.values()), "futoi_recent: a complete-to-yesterday month is not refreshed")
    # universe from sparse snapshots (plan only)
    plan(planonly, "futoi", sample_every=700)
    db = sqlite3.connect(planonly / "state" / "tasks.sqlite")
    uni = json.loads(db.execute("SELECT v FROM kv WHERE k='futoi:universe'").fetchone()[0])
    db.close()
    check({"si", "br", "ri", "usdrubf"} <= set(uni["tickers"]), f"futoi universe {len(uni['tickers'])} tickers incl. si, br, ri, usdrubf")
    pt = tasks(planonly, "futoi")
    months = {v[3]["year"] * 12 + v[3]["month"] for v in pt.values()}
    last_ok = cutoff.year * 12 + cutoff.month - (0 if (cutoff + dt.timedelta(days=1)).day == 1 else 1)
    check(bool(pt) and max(months) <= last_ok, f"futoi plan: {len(pt)} tasks, only months ended by the anonymous cutoff")
    check(min(months) == 2020 * 12 + 1, "futoi plan starts at 2020-01")


def test_netflow2(root: Path, planonly: Path) -> None:
    print("\n== netflow2 ==")
    plan(root, "netflow2", tickers=["SBER"])
    cli(root, "run", "--lane", "iss", "--rate", "2", "--apim-rate", "2", "--workers", "1", "--dataset", "netflow2")
    ts = tasks(root, "netflow2")
    check(ts.get("sber", ("",))[0] == "done", f"netflow2 sber done {ts}")
    f = lake(root, "netflow2", "ticker=sber", "netflow2.parquet")
    check(f.exists(), f"file {f.relative_to(root)}")
    if f.exists():
        t = pq.read_table(f)
        d = t.column("date").to_pylist()
        check(d == sorted(d) and dup_count(t, ("date",)) == 0, "netflow2 sber: dates ascending and unique")
        check(d[0] == dt.date(2007, 1, 15) and d[-1] == dt.date(2023, 7, 14),
              f"netflow2 sber: {d[0]} .. {d[-1]} == 2007-01-15 .. 2023-07-14")
        check(t.num_rows > 3000, f"netflow2 sber: several 1000-row windows ({t.num_rows} rows)")
        doc = asyncio.run(direct("iss", "/analyticalproducts/netflow2/securities", {"date": "2023-07-14"}))
        ref = [r for r in rows(doc, "netflow2") if r["ticker"] == "SBER"]
        last = t.slice(t.num_rows - 1).to_pylist()[0]
        check(bool(ref) and all(last[k.lower()] == v for k, v in ref[0].items() if k != "date"),
              "netflow2 sber 2023-07-14 row == the market list's SBER row")
    plan(planonly, "netflow2", sample_months=100)
    pt = tasks(planonly, "netflow2")
    check({"sber", "gazp", "lkoh"} <= set(pt), f"netflow2 universe from sparse samples: {len(pt)} tickers")


class FakeFutoi:
    """Offline stand-in for Ctx: serves /futoi/securities/{t}?from&till like ISS (newest first, <= 1000 rows, no
    pagination) from `per_day` rows per day; `faults` = {call number: 'empty' | 'short'} spoils one answer."""

    def __init__(self, per_day: dict[dt.date, int], faults: dict[int, str] | None = None):
        self.per_day, self.faults, self.calls = per_day, faults or {}, 0
        self.clients = {"iss": None}
        self.extra: dict = {}
        self.requests = 0

    async def get(self, host, path, params=None):
        self.calls += 1
        self.requests += 1
        lo, hi = dt.date.fromisoformat(params["from"]), dt.date.fromisoformat(params["till"])
        data = []
        for d in sorted(self.per_day, reverse=True):
            if lo <= d <= hi:
                data += [[d.isoformat(), f"{i:05d}", "Si", "FIZ", 1, i] for i in range(self.per_day[d] - 1, -1, -1)]
        data = data[:FUTOI_CAP]
        fault = self.faults.get(self.calls)
        if fault == "empty":
            data = []
        elif fault == "short":
            data = data[5:]                                   # the newest (cut) day comes back incomplete
        cols = ["tradedate", "tradetime", "ticker", "clgroup", "sess_id", "seqnum"]
        types = ["date", "string", "string", "string", "int32", "int32"]
        return {"futoi": {"columns": cols, "data": data,
                          "metadata": {c: {"type": t} for c, t in zip(cols, types)}}, "_elapsed": 0.01}


def test_guards(base: Path) -> None:
    print("\n== guards: futoi windows (offline) ==")
    days5 = {dt.date(2024, 3, d): 400 for d in range(1, 6)}
    lo, hi = dt.date(2024, 3, 1), dt.date(2024, 3, 31)
    fake = FakeFutoi(days5)
    t = pa.concat_tables(asyncio.run(_futoi_walk(fake, "iss", "si", lo, hi)))
    per = {}
    for d in t.column("tradedate").to_pylist():
        per[d] = per.get(d, 0) + 1
    check(per == days5 and fake.calls == 3, f"walk: 5 days x 400 rows in 3 windows, every day complete ({fake.calls} calls)")
    for fault in ("empty", "short"):
        try:
            asyncio.run(_futoi_walk(FakeFutoi(days5, {2: fault}), "iss", "si", lo, hi))
            check(False, f"walk: {fault} continuation window must raise IncompleteData")
        except IncompleteData as e:
            check(True, f"walk: {fault} continuation window -> IncompleteData ({str(e)[:70]})")
    fake = FakeFutoi(days5, {1: "empty"})
    t = pa.concat_tables(asyncio.run(_futoi_walk(fake, "iss", "si", lo, hi)))
    check(t.num_rows == 2000 and fake.calls == 4, "walk: an empty first window is asked again and the month is complete")
    fake = FakeFutoi({})
    parts = asyncio.run(_futoi_walk(fake, "iss", "si", lo, hi))
    check(parts == [] and fake.calls == 2, "walk: a really empty month = 2 requests, no rows")

    print("\n== guards: apim token (live, ~8 requests) ==")
    root = base / "guard"
    p = get_paths(root)

    async def guard(err: str):
        st = State(p.state / "tasks.sqlite")
        c = Client("apim", rate=2)
        try:
            await token_guard(Ctx(p, st, {"apim": c}), AccessDenied(err))
            return "returned"
        except TokenRejected:
            return "TokenRejected"
        finally:
            await c.aclose()
            st.close()
    # a 401 is raised by the client itself as http.TokenRejected (framework since 2026-09-26 18:14): the runner puts
    # the task back without spending an attempt and stops lane apim -- the module must use that very class
    check(TokenRejected is HttpTokenRejected, "the module raises the framework's TokenRejected (runner: no attempt "
                                              "spent, lane apim stopped)")
    check(asyncio.run(guard("apim/datashop/x: HTML answer (denied)")) == "returned"
          and not (p.state / "stop-apim").exists(),
          "an HTML refusal with a live token -> stays a permanent AccessDenied, lane keeps running")
    check(asyncio.run(guard("apim/datashop/x: HTTP 403")) == "returned",
          "a 403 with a live token -> stays a permanent AccessDenied")
    # end to end: the runner with a rejected token (a fake MOEX_TOKEN value for the subprocess only)
    plan(root, "algopack", markets=["fx"], datasets=["hi2"], start="2026-09-21", end="2026-09-22", verify_days=0)
    cli(root, "run", "--lane", "apim", "--apim-rate", "2", "--workers", "1", "--dataset", "algopack",
        env={"MOEX_TOKEN": "not-a-real-token"})
    ts = tasks(root, "algopack")
    check((p.state / "stop-apim").exists(), "rejected token: state/stop-apim created, the lane stopped")
    check(sum(v[0] == "pending" for v in ts.values()) == 2 and sum(v[0] == "failed" for v in ts.values()) == 0,
          f"rejected token: no task failed, both still pending {[(k, v[0]) for k, v in ts.items()]}")
    check(any("TokenRejected" in (v[2] or "") for v in ts.values()), "rejected token: TokenRejected recorded on the task")
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    with db:
        db.execute("UPDATE tasks SET not_before=NULL")          # skip the runner's retry delay
    db.close()
    cli(root, "run", "--lane", "apim", "--apim-rate", "2", "--workers", "1", "--dataset", "algopack")
    ts = tasks(root, "algopack")
    check(all(v[0] == "done" for v in ts.values()) and not (p.state / "stop-apim").exists(),
          "restart with the real token: stop file cleared, tasks done")


# ── extra checks ────────────────────────────────────────────────────────────────────────────────────────────────────
class FakeAlgo:
    """Offline stand-in for Ctx serving /datashop/algopack/xx/tradestats?date=D like apim: pages of 1000 rows,
    data.cursor (INDEX, TOTAL, PAGESIZE), data.dates (from, till). `iss.only=data.cursor` = the tiny probe.
    faults = {call number: 'empty' | 'total' | 'index' | 'shift' | 'nodates'} spoils one answer."""

    def __init__(self, paths, n: int, date: str, till: str = "2026-09-25", faults: dict | None = None,
                 probe_total: int = 500, dup: bool = False, other_date: bool = False):
        self.paths, self.date, self.till, self.faults = paths, date, till, faults or {}
        self.probe_total, self.calls, self.requests, self.extra, self.clients = probe_total, 0, 0, {}, {"apim": None}
        self.data = []
        for i in range(n):
            bar, sec = divmod(i, 25)
            tt = f"{10 + (5 + 5 * bar) // 60:02d}:{(5 + 5 * bar) % 60:02d}:00"
            self.data.append([date, tt, f"S{sec:02d}", float(i), f"{date} {tt}"])
        if dup and n:
            self.data.insert(1, list(self.data[0]))       # a duplicate row that is really in the source
        if other_date and n:
            self.data[-1][0] = "2020-01-02"

    async def get(self, host, path, params=None):
        self.calls += 1
        self.requests += 1
        fault = self.faults.get(self.calls)
        total = len(self.data) if params.get("date") == self.date else self.probe_total
        cur = {"columns": ["INDEX", "TOTAL", "PAGESIZE"], "data": [[int(params.get("start", 0)), total, 1000]]}
        if params.get("iss.only") == "data.cursor":
            return {"data.cursor": cur, "_elapsed": 0.01}
        start = int(params.get("start", 0))
        page = self.data[max(0, start - 5):start + 995] if fault == "shift" else self.data[start:start + 1000]
        if fault == "empty":
            page = []
        if fault == "total":
            cur["data"][0][1] = total + 1
        if fault == "index":
            cur["data"][0][0] = start + 1
        cols = ["tradedate", "tradetime", "secid", "val", "SYSTIME"]
        types = ["date", "time", "string", "double", "datetime"]
        doc = {"data": {"columns": cols, "data": page, "metadata": {c: {"type": t} for c, t in zip(cols, types)}},
               "data.cursor": cur, "_elapsed": 0.01}
        if fault != "nodates":
            doc["data.dates"] = {"columns": ["from", "till"], "data": [["2020-01-03", self.till]]}
        return doc


class FakeNetflow:
    """Offline stand-in for Ctx serving /netflow2/securities/zz?from&till: ascending dates, at most `cap` rows."""

    def __init__(self, paths, days: list, cap: int = 1000, faults: dict | None = None):
        self.paths, self.days, self.cap, self.faults = paths, days, cap, faults or {}
        self.calls, self.requests, self.extra, self.clients = 0, 0, {}, {"iss": None}

    async def get(self, host, path, params=None):
        self.calls += 1
        self.requests += 1
        lo, hi = dt.date.fromisoformat(params["from"]), dt.date.fromisoformat(params["till"])
        data = [[d.isoformat(), "ZZ", i] for i, d in enumerate(self.days) if lo <= d <= hi][:self.cap]
        if self.faults.get(self.calls) == "empty":
            data = []
        cols, types = ["date", "ticker", "vol"], ["date", "string", "int64"]
        return {"netflow2": {"columns": cols, "data": data, "metadata": {c: {"type": t} for c, t in zip(cols, types)}},
                "_elapsed": 0.01}


def test_offline(base: Path) -> None:
    print("\n== offline: AlgoPack day loop, empty days, netflow2 walk (fake servers) ==")
    p = get_paths(base / "offline")
    ap = REGISTRY["algopack"]

    def run(fake, date: str):
        t = Task("algopack", f"xx/tradestats/{date}", "apim", 0, {"market": "xx", "dataset": "tradestats",
                                                                      "date": date})
        try:
            return asyncio.run(ap._run(fake, t)), None
        except IncompleteData as e:
            return None, str(e)
        except RetryLater as e:
            return None, f"RetryLater({e.seconds:.0f}s): {e}"

    def out(date: str) -> Path:
        return p.lake / "algopack" / "market=xx" / "dataset=tradestats" / f"year={date[:4]}" / f"{date}.parquet"

    d = "2024-03-05"                                           # a Tuesday
    fake = FakeAlgo(p, 2500, d)
    n, err = run(fake, d)
    t = pq.read_table(out(d)) if out(d).exists() else None
    check(n == 2500 and fake.calls == 3 and t is not None and t.num_rows == 2500
          and t.column("val").to_pylist() == [float(i) for i in range(2500)],
          f"3 pages (1000+1000+500): all 2500 rows once, in source order ({n}, {fake.calls} calls, {err})")
    shutil.rmtree(p.lake / "algopack")
    fake = FakeAlgo(p, 2000, d)
    n, err = run(fake, d)
    check(n == 2000 and fake.calls == 2, f"TOTAL 2000 = exactly 2 pages: no extra request at the boundary ({fake.calls})")
    shutil.rmtree(p.lake / "algopack")
    for fault, what in (("empty", "an empty page 2 of 3"), ("total", "TOTAL changing while paging"),
                        ("index", "INDEX != start"), ("shift", "a shifted page 2 (5 rows twice, 5 rows missing)")):
        fake = FakeAlgo(p, 2500, d, faults={2: fault})
        n, err = run(fake, d)
        check(n is None and err is not None and not out(d).exists(),
              f"{what} -> IncompleteData, no file ({(err or '')[:80]})")
    fake = FakeAlgo(p, 1500, d, dup=True)
    n, err = run(fake, d)
    check(n == 1501 and out(d).exists() and read_meta(out(d)).get("duplicate_keys") == 1 and fake.calls == 4,
          f"a duplicate that is really in the source: re-fetched, reproducible -> kept and flagged ({n}, {err})")
    shutil.rmtree(p.lake / "algopack")
    n, err = run(FakeAlgo(p, 1500, d, other_date=True), d)
    check(n is None and "other dates" in (err or ""), "rows of another tradedate -> IncompleteData")
    # empty days
    fake = FakeAlgo(p, 0, d)
    n, err = run(fake, d)
    check(n == 0 and fake.calls == 2 and not out(d).exists(),
          f"empty weekday, healthy source: done with 0 rows after 1 probe of data.dates.till ({fake.calls} calls)")
    n, err = run(FakeAlgo(p, 0, d, probe_total=0), d)
    check(n is None and "not healthy" in (err or ""), "empty weekday and data.dates.till answers TOTAL=0 -> IncompleteData")
    n, err = run(FakeAlgo(p, 0, d, faults={1: "nodates"}), d)
    check(n is None and "without data.dates" in (err or ""), "empty answer without data.dates -> IncompleteData")
    n, err = run(FakeAlgo(p, 0, d, till="2024-03-01"), d)
    check(n is None and (err or "").startswith("RetryLater") and "not published yet" in err,
          f"empty day after data.dates.till -> RetryLater, no attempt spent ({(err or '')[:40]})")
    n, err = run(FakeAlgo(p, 0, d, till=d), d)
    check(n is None and "till itself" in (err or ""), "TOTAL=0 on data.dates.till itself -> IncompleteData")
    fake = FakeAlgo(p, 0, "2024-03-09")                       # Saturday before the weekend sessions (2025-03-01)
    n, err = run(fake, "2024-03-09")
    check(n == 0 and fake.calls == 1, f"empty Saturday of 2024: accepted without a probe ({fake.calls} call)")
    fake = FakeAlgo(p, 0, "2025-03-02")                       # Sunday in the weekend-session era
    n, err = run(fake, "2025-03-02")
    check(n == 0 and fake.calls == 2, f"empty Sunday of 2025-03+: probed ({fake.calls} calls)")
    write_parquet(out(d), pa.table({"tradedate": [dt.date(2024, 3, 5)], "x": [1]}), {"rows": 1})
    n, err = run(FakeAlgo(p, 0, d), d)
    check(n is None and "lake holds" in (err or "") and out(d).exists(),
          "TOTAL=0 for a date the lake holds rows of -> IncompleteData, file kept")
    # plan options: an `end` covers its whole period; futoi plans months (no network: tickers given)
    check(_date_hi("2024-12") == dt.date(2024, 12, 31) and _date_hi("2024") == dt.date(2024, 12, 31)
          and _date_hi(2024) == dt.date(2024, 12, 31) and _date_hi("2024-02") == dt.date(2024, 2, 29)
          and _date_hi("2024-12-05") == dt.date(2024, 12, 5) and _date_hi(None) is None,
          "end='YYYY-MM' / 'YYYY' = last day of that month / year")

    async def fplan(**o):
        st = State(p.state / "tasks.sqlite")
        try:
            return sorted(t.key for t in await REGISTRY["futoi"].plan(Ctx(p, st, {}), tickers=["si"], **o))
        finally:
            st.close()
    for o, exp in (({"start": "2020-01", "end": "2020-01"}, ["si/2020-01"]),
                   ({"start": "2024-03-15", "end": "2024-03"}, ["si/2024-03"]),
                   ({"start": "2019-06", "end": "2020-02-10"}, ["si/2020-01", "si/2020-02"])):
        got = asyncio.run(fplan(**o))
        check(got == exp, f"plan futoi {o} -> {got} (expected {exp})")
    # netflow2 walk: never stops on a short answer
    days = [dt.date(2007, 1, 15) + dt.timedelta(days=i) for i in range(0, 6000, 1)
            if (dt.date(2007, 1, 15) + dt.timedelta(days=i)).weekday() < 5]
    days = [x for x in days if x <= dt.date(2023, 7, 14)]
    nf = REGISTRY["netflow2"]
    nf_file = p.lake / "netflow2" / "ticker=zz" / "netflow2.parquet"
    for cap, faults, what in ((1000, {}, "cap 1000"), (500, {}, "a server cap lowered to 500"),
                              (1000, {2: "empty"}, "a spurious empty answer in the middle")):
        fake = FakeNetflow(p, days, cap, faults)
        n = asyncio.run(nf.run(fake, Task("netflow2", "zz", "iss", 0, {"ticker": "zz"})))
        got = pq.read_table(nf_file).column("date").to_pylist() if nf_file.exists() else []
        exp_calls = math.ceil(len(days) / cap) + 2 + len(faults)
        check(n == len(days) and got == days and fake.calls == exp_calls,
              f"netflow2 walk, {what}: {n} of {len(days)} days, {fake.calls} requests (expected {exp_calls})")
        nf_file.unlink(missing_ok=True)


def run_inproc(root: Path, lane: str, dataset: str) -> tuple[dict, float]:
    """The real runner, in this process (2 req/s), so its CPU time can be measured. Returns (counters, cpu_s)."""
    c0 = time.process_time()
    counters = asyncio.run(run_lane(lane, 2, 2, [dataset], str(root), apim_rate=2))
    return counters, time.process_time() - c0


def test_review(base: Path) -> None:
    print("\n== review: first day of history, empty days, weekend sessions, schemas across years, idempotency ==")
    root = base / "review"
    one = {"verify_days": 0}
    for mk, dss, s, e in [(["eq", "fo", "fx"], ["tradestats"], "2020-01-03", "2020-01-03"),
                          (["eq", "fo"], ["hi2"], "2020-01-03", "2020-01-03"),
                          (["fx"], ["obstats"], "2020-01-03", "2020-01-03"),
                          (["eq", "fo"], ["alerts"], "2023-12-30", "2024-01-03"),   # alerts start 2024-01-03
                          (["eq"], ["tradestats"], "2022-03-01", "2022-03-01"),     # eq halted (weekday)
                          (["eq"], ["tradestats"], "2024-01-01", "2024-01-01"),     # holiday
                          (["eq"], ["tradestats"], "2025-03-01", "2025-03-01"),     # first weekend session
                          (["fo"], ["tradestats"], "2025-06-14", "2025-06-14"),     # Saturday, no fo session yet
                          (["fx"], ["tradestats"], "2024-09-16", "2024-09-16"),     # fx dip (108 rows)
                          (["eq", "fo"], ["hi2"], "2026-09-22", "2026-09-22")]:     # 2 pages, 11-metric groups
        plan(root, "algopack", markets=mk, datasets=dss, start=s, end=e, **one)
    ts = tasks(root, "algopack")
    check(sorted(k for k in ts if "alerts" in k) == ["eq/alerts/2024-01-03", "fo/alerts/2024-01-03"],
          f"alerts planned from 2024-01-03 only {sorted(k for k in ts if 'alerts' in k)}")
    cnt, cpu = run_inproc(root, "apim", "algopack")
    ts = tasks(root, "algopack")
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    req = dict(db.execute("SELECT key, requests FROM tasks WHERE dataset='algopack'").fetchall())
    db.close()
    nreq = sum(v or 0 for v in req.values())
    print(f"  info: CPU {cpu:.2f} s for {nreq} requests, {sum(v[1] or 0 for v in ts.values())} rows "
          f"-> {1000 * cpu / max(nreq, 1):.0f} ms per request (in-process runner, includes planning-free run only)")
    check(all(v[0] == "done" for v in ts.values()),
          f"all review tasks done {[(k, v[0], (v[2] or '')[:60]) for k, v in ts.items() if v[0] != 'done']}")

    def f(m, ds, date):
        return lake(root, "algopack", f"market={m}", f"dataset={ds}", f"year={date[:4]}", f"{date}.parquet")

    tabs = {}
    for m, ds, date in [("eq", "tradestats", "2020-01-03"), ("fo", "tradestats", "2020-01-03"),
                        ("fx", "tradestats", "2020-01-03"), ("eq", "hi2", "2020-01-03"), ("fo", "hi2", "2020-01-03"),
                        ("fx", "obstats", "2020-01-03"), ("eq", "alerts", "2024-01-03"),
                        ("fo", "alerts", "2024-01-03"), ("eq", "tradestats", "2025-03-01"),
                        ("fx", "tradestats", "2024-09-16"), ("eq", "hi2", "2026-09-22"), ("fo", "hi2", "2026-09-22")]:
        if check(f(m, ds, date).exists(), f"file {m}/{ds}/{date}"):
            tabs[(m, ds, date)] = check_algopack_file(f(m, ds, date), m, ds, date)
            check("schema_diff" not in read_meta(f(m, ds, date)), f"{m}/{ds}/{date}: columns == research §2.5 set")
    # first day of history, pagination over 12 pages: TOTAL confirmed by an independent cursor request
    t = tabs.get(("eq", "tradestats", "2020-01-03"))
    if t is not None:
        doc = asyncio.run(direct("apim", "/datashop/algopack/eq/tradestats",
                                 {"date": "2020-01-03", "iss.only": "data.cursor"}))
        tot = cursor(doc, "data")["TOTAL"]
        tt = t.column("tradetime").to_pylist()
        check(t.num_rows == tot and t.num_rows > 11000, f"eq/tradestats 2020-01-03: {t.num_rows} rows == fresh TOTAL {tot}"
              f" (12 pages)")
        check(min(tt) == "10:05:00" and max(tt) == "18:40:00" and len(set(t.column("secid").to_pylist())) >= 200,
              f"eq 2020-01-03: bars {min(tt)}..{max(tt)} (10:05..18:40, no evening session), "
              f"{len(set(t.column('secid').to_pylist()))} secids")
    for m, n_min in (("eq", 700), ("fo", 200)):
        t = tabs.get((m, "hi2", "2020-01-03"))
        if t is not None:
            k = len(set(t.column("secid").to_pylist()))
            check(t.num_rows == 11 * k and t.num_rows >= n_min, f"{m}/hi2 2020-01-03: {t.num_rows} rows = 11 x {k}")
    t = tabs.get(("eq", "tradestats", "2025-03-01"))
    if t is not None:
        tt = t.column("tradetime").to_pylist()
        check(t.num_rows > 1000 and min(tt) >= "10:00:00" and max(tt) <= "19:00:00",
              f"eq 2025-03-01 (first weekend session): {t.num_rows} rows, bars {min(tt)}..{max(tt)}")
    t = tabs.get(("fx", "tradestats", "2024-09-16"))
    check(t is not None and 50 <= t.num_rows <= 300, f"fx/tradestats 2024-09-16 (dip): {t.num_rows if t else None} rows")
    for key, what in (("eq/tradestats/2022-03-01", "eq halted 2022-03-01 (Tue)"),
                      ("eq/tradestats/2024-01-01", "holiday 2024-01-01 (Mon)"),
                      ("fo/tradestats/2025-06-14", "fo Saturday 2025-06-14")):
        m, ds, date = key.split("/")
        check(ts[key][0] == "done" and ts[key][1] == 0 and not f(m, ds, date).exists() and req.get(key) == 2,
              f"{what}: done, 0 rows, no file, 2 requests (page + health probe) ({ts[key][:2]}, {req.get(key)} req)")
    # schemas stable across years (names and types)
    for a, b in ((("eq", "tradestats", "2020-01-03"), ("eq", "tradestats", "2025-03-01")),
                 (("fx", "tradestats", "2020-01-03"), ("fx", "tradestats", "2024-09-16")),
                 (("eq", "hi2", "2020-01-03"), ("eq", "hi2", "2026-09-22")),
                 (("fo", "hi2", "2020-01-03"), ("fo", "hi2", "2026-09-22"))):
        if a in tabs and b in tabs:
            sa = {x.name: str(x.type) for x in tabs[a].schema}
            sb = {x.name: str(x.type) for x in tabs[b].schema}
            check(sa == sb, f"schema {a[0]}/{a[1]}: {a[2]} == {b[2]} "
                            f"{ {k: (sa.get(k), sb.get(k)) for k in set(sa) | set(sb) if sa.get(k) != sb.get(k)} }")
    # cross-source 2020: AlgoPack fx trades of USD000UTSTOM == CETS daily history NUMTRADES
    t = tabs.get(("fx", "tradestats", "2020-01-03"))
    if t is not None:
        s = pc.sum(t.filter(pc.equal(t.column("secid"), "USD000UTSTOM")).column("trades")).as_py()
        doc = asyncio.run(direct("iss", "/history/engines/currency/markets/selt/boards/CETS/securities/USD000UTSTOM",
                                 {"from": "2020-01-03", "till": "2020-01-03"}))
        h = rows(doc, "history")
        n = h[0].get("NUMTRADES") if h else None
        check(s == n, f"fx/tradestats USD000UTSTOM 2020-01-03: sum(trades) {s} == ISS history CETS NUMTRADES {n}")
    # idempotency: the same task run again gives the same table (fo 5 pages; eq/hi2 page boundary inside a secid)
    again = ["fo/tradestats/2020-01-03", "eq/hi2/2026-09-22"]
    before = {k: pq.read_table(f(*k.split("/"))) for k in again}
    meta0 = {k: read_meta(f(*k.split("/"))) for k in again}
    st = State(root / "state" / "tasks.sqlite")
    st.requeue("algopack", again)
    st.close()
    time.sleep(1.1)
    run_inproc(root, "apim", "algopack")
    for k in again:
        t2 = pq.read_table(f(*k.split("/")))
        m2 = read_meta(f(*k.split("/")))
        same = t2.replace_schema_metadata(None).equals(before[k].replace_schema_metadata(None))
        check(same and m2["rows"] == meta0[k]["rows"] and m2["fetched_at"] != meta0[k]["fetched_at"],
              f"re-run {k}: identical table ({t2.num_rows} rows), same path, only fetched_at changed")


def test_review_futoi(base: Path) -> None:
    root = base / "review_futoi"
    print("\n== review: futoi first month of history, weekend rows, idempotency ==")
    plan(root, "futoi", tickers=["si"], start="2020-01", end="2020-01")
    plan(root, "futoi", tickers=["si"], start="2026-08", end="2026-08")
    run_inproc(root, "iss", "futoi")
    ft = tasks(root, "futoi")
    check(all(v[0] == "done" for v in ft.values()) and len(ft) == 2, f"futoi si 2020-01, 2026-08 done {ft and {k: v[:2] for k, v in ft.items()}}")
    fa = lake(root, "futoi", "ticker=si", "year=2020", "2020-01.parquet")
    fb = lake(root, "futoi", "ticker=si", "year=2026", "2026-08.parquet")
    if check(fa.exists() and fb.exists(), "futoi files 2020-01 and 2026-08"):
        ta, tb = pq.read_table(fa), pq.read_table(fb)
        first = ta.filter(pc.equal(ta.column("tradedate"), pa.scalar(dt.date(2020, 1, 3), pa.date32())))
        doc = asyncio.run(direct("iss", "/analyticalproducts/futoi/securities/si", {"from": "2020-01-03", "till": "2020-01-03"}))
        tt = first.column("tradetime").to_pylist()
        check(min(ta.column("tradedate").to_pylist()) == dt.date(2020, 1, 3) and first.num_rows == len(doc["futoi"]["data"])
              and first.num_rows > 0 and min(tt) >= "19:00:00",
              f"futoi si 2020-01-03 (first day, evening only): {first.num_rows} rows == one-day request "
              f"{len(doc['futoi']['data'])}, from {min(tt) if tt else None}")
        wk = sorted({d for d in tb.column("tradedate").to_pylist() if d.weekday() >= 5})
        tsd = {r["tradedate"]: r["trade_session_date"] for r in tb.select(["tradedate", "trade_session_date"]).to_pylist()
               if r["tradedate"] in wk}
        check(bool(wk) and all(v is not None and v.weekday() == 0 and v > k for k, v in tsd.items()),
              f"futoi si 2026-08: weekend rows on {len(wk)} days, trade_session_date = next Monday")
        if wk:
            day = wk[0]
            doc = asyncio.run(direct("iss", "/analyticalproducts/futoi/securities/si",
                                     {"from": day.isoformat(), "till": day.isoformat()}))
            k = sum(1 for x in tb.column("tradedate").to_pylist() if x == day)
            check(k == len(doc["futoi"]["data"]) and k > 0, f"futoi si {day} (weekend): {k} rows == one-day request")
        check(dup_count(tb, FUTOI_KEY) == 0 and read_meta(fb)["hosts"] == ["iss"],
              f"futoi si 2026-08: key unique, anonymous ({tb.num_rows} rows)")
        st = State(root / "state" / "tasks.sqlite")
        st.requeue("futoi", ["si/2020-01"])
        st.close()
        run_inproc(root, "iss", "futoi")
        check(pq.read_table(fa).replace_schema_metadata(None).equals(ta.replace_schema_metadata(None)),
              "futoi re-run si/2020-01: identical table")

    print("\n== review: netflow2 walk until an empty answer ==")
    plan(root, "netflow2", tickers=["GAZP"])
    run_inproc(root, "iss", "netflow2")
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    st_, n, r = db.execute("SELECT status, rows, requests FROM tasks WHERE dataset='netflow2' AND key='gazp'").fetchone()
    db.close()
    fn = lake(root, "netflow2", "ticker=gazp", "netflow2.parquet")
    if check(st_ == "done" and fn.exists(), f"netflow2 gazp done ({st_})"):
        d = pq.read_table(fn).column("date").to_pylist()
        check(d == sorted(set(d)) and d[-1] <= dt.date(2023, 7, 14) and n == len(d),
              f"netflow2 gazp: {len(d)} unique ascending dates {d[0]}..{d[-1]}")
        check(r == math.ceil(n / 1000) + 2, f"netflow2 gazp: {r} requests == ceil({n}/1000) + 2 (empty end asked twice)")


# ── second round of extra checks (2026-09-26) ───────────────────────────────────────────────────────────────────────
class FakeDates:
    """Offline stand-in for Ctx answering plan-time requests: data.dates (from 2020-01-03, `till`) and the verify
    probes iss.only=data.cursor (TOTAL from `totals`, default 0); records the dates probed."""

    def __init__(self, paths, state, till: dt.date, totals: dict | None = None):
        self.paths, self.state, self.till, self.totals = paths, state, till, totals or {}
        self.clients, self.extra, self.requests, self.probed = {"apim": None}, {}, 0, []

    async def get(self, host, path, params=None):
        self.requests += 1
        if params.get("iss.only") == "data.cursor":
            self.probed.append(params["date"])
            return {"data.cursor": {"columns": ["INDEX", "TOTAL", "PAGESIZE"],
                                    "data": [[0, self.totals.get(params["date"], 0), 1000]]}, "_elapsed": 0.01}
        return {"data.dates": {"columns": ["from", "till"], "data": [["2020-01-03", self.till.isoformat()]]},
                "_elapsed": 0.01}


class FakeFutoiRefuse(FakeFutoi):
    """FakeFutoi whose anonymous host answers the 14-day refusal (HTTP 200 + ERROR_MESSAGE) to everything."""

    async def get(self, host, path, params=None):
        if host == "iss":
            self.calls += 1
            self.requests += 1
            return {"futoi": {"columns": ["ERROR_MESSAGE"], "data": [["Free users can't receive data for the last "
                                                                      "14 days"]],
                              "metadata": {"ERROR_MESSAGE": {"type": "string"}}}, "_elapsed": 0.01}
        return await super().get(host, path, params)


def test_review2_offline(base: Path) -> None:
    print("\n== review2 (offline): traded Saturdays probed, verify window vs start, stall warning, futoi hosts ==")
    p = get_paths(base / "review2_offline")
    ap = REGISTRY["algopack"]

    def run(fake, date: str):
        t = Task("algopack", f"xx/tradestats/{date}", "apim", 0, {"market": "xx", "dataset": "tradestats",
                                                                      "date": date})
        try:
            return asyncio.run(ap._run(fake, t)), None
        except IncompleteData as e:
            return None, str(e)

    sat = dt.date(2024, 4, 27)
    check(may_trade(sat) and may_trade(dt.date(2021, 2, 20)) and not may_trade(dt.date(2024, 4, 20))
          and not may_trade(dt.date(2024, 4, 28)) and may_trade(dt.date(2025, 3, 2)) and may_trade(dt.date(2024, 3, 5))
          and len(WORKING_WEEKEND_DAYS) == 5 and all(d.weekday() == 5 for d in WORKING_WEEKEND_DAYS),
          "may_trade: weekdays, the 5 traded Saturdays of the exchange calendar, every day since 2025-03-01")
    fake = FakeAlgo(p, 0, sat.isoformat())
    n, err = run(fake, sat.isoformat())
    check(n == 0 and fake.calls == 2, f"empty working Saturday 2024-04-27 + healthy source: probed, accepted "
                                      f"({fake.calls} calls; before the fix: 1 call, no probe)")
    n, err = run(FakeAlgo(p, 0, sat.isoformat(), probe_total=0), sat.isoformat())
    check(n is None and "not healthy" in (err or ""),
          "empty working Saturday 2024-04-27 + source answering 0 for everything -> IncompleteData (was: done, 0 rows)")
    fake = FakeAlgo(p, 0, "2024-04-20")
    n, err = run(fake, "2024-04-20")
    check(n == 0 and fake.calls == 1, "ordinary Saturday 2024-04-20: still accepted without a probe")

    # the TOTAL re-check window must not shrink with `start` (daily.py passes start = first day of the month)
    yday = today_msk() - dt.timedelta(days=1)
    st = State(p.state / "tasks.sqlite")
    try:
        done = [yday - dt.timedelta(days=i) for i in range(1, 9)]          # yday-1 .. yday-8, all done with 33 rows
        st.add([Task("algopack", f"fx/hi2/{d.isoformat()}", "apim", 0, {}) for d in done])
        with st.db:
            st.db.execute("UPDATE tasks SET status='done', rows=33 WHERE dataset='algopack'")
        changed = (yday - dt.timedelta(days=3)).isoformat()
        fake = FakeDates(p, st, yday, {d.isoformat(): (34 if d.isoformat() == changed else 33) for d in done})
        ts = asyncio.run(ap.plan(fake, markets=["fx"], datasets=["hi2"], start=yday.isoformat(), verify_days=7))
        exp = sorted(d.isoformat() for d in done if d >= yday - dt.timedelta(days=7))
        status = dict(st.db.execute("SELECT key, status FROM tasks WHERE dataset='algopack'").fetchall())
        check([t.key for t in ts] == [f"fx/hi2/{yday.isoformat()}"] and sorted(fake.probed) == exp,
              f"verify with start=yesterday re-checks the 7 done days before it ({len(fake.probed)} probed, expected "
              f"{len(exp)}; before the fix: 0)")
        check(status[f"fx/hi2/{changed}"] == "pending" and sum(v == "pending" for v in status.values()) == 1,
              f"verify: the date whose TOTAL changed ({changed}) requeued, the others stay done")
        # stall warning: planning stops at data.dates.till -> a till that stops moving is reported
        for lag, warn in ((0, False), (STALL_DAYS, False), (STALL_DAYS + 16, True)):
            till = yday - dt.timedelta(days=lag)
            fake = FakeDates(p, st, till)
            ts = asyncio.run(ap.plan(fake, markets=["fx"], datasets=["hi2"],
                                     start=(till - dt.timedelta(days=2)).isoformat(), verify_days=0))
            notes = fake.extra.get("plan_errors", [])
            check(any("behind yesterday" in x for x in notes) == warn and fake.requests == 1
                  and [t.key for t in ts][0] == f"fx/hi2/{till.isoformat()}" and len(ts) == 3,
                  f"till {lag} days before yesterday: warning {warn}, planned up to till, 1 request ({notes[:1]})")
    finally:
        st.close()

    # futoi: metadata `hosts` names the host really used after an anonymous refusal
    fake = FakeFutoiRefuse({dt.date(2024, 3, d): 400 for d in range(1, 6)})
    fake.clients = {"iss": None, "apim": None}
    t, hosts = asyncio.run(futoi_range(fake, "si", dt.date(2024, 3, 1), dt.date(2024, 3, 31)))
    check(t.num_rows == 2000 and hosts == ["iss", "apim"],
          f"futoi refused anonymously -> read through apim, hosts {hosts} (before the fix: ['iss'])")

    # token (framework since 18:14: http.TokenRejected on 401, runner releases without an attempt, doc['_marker'])
    def raised(fn):
        try:
            fn()
        except Exception as e:                                  # noqa: BLE001 -- the type is what is checked
            return type(e)
        return None
    check(raised(lambda: check_grant({"_marker": "denied"}, "apim", "x")) is NotGranted
          and raised(lambda: check_grant({"_marker": "granted"}, "apim", "x")) is None
          and raised(lambda: check_grant({}, "apim", "x")) is None
          and raised(lambda: check_grant({"_marker": "denied"}, "iss", "x")) is None,
          "check_grant (D-016): apim marker 'denied' -> NotGranted (AccessDenied, probed by token_guard); 'granted', no header or iss -> fine")

    class Denied(FakeAlgo):
        async def get(self, host, path, params=None):
            return {**await super().get(host, path, params), "_marker": "denied"}
    d = "2024-03-06"
    fake = Denied(p, 1500, d)
    try:
        asyncio.run(ap.run(fake, Task("algopack", f"xx/tradestats/{d}", "apim", 0,
                                      {"market": "xx", "dataset": "tradestats", "date": d})))
        got = "done"
    except HttpTokenRejected:
        got = "TokenRejected"
    check(got == "TokenRejected" and fake.calls >= 2
          and not (p.lake / "algopack" / "market=xx" / "dataset=tradestats" / "year=2024" / f"{d}.parquet").exists(),
          f"an AlgoPack page whose marker is not 'granted' -> token probe -> TokenRejected if probe denied, no file ({got})")

    class Probe:
        def __init__(self, answer):
            self.answer, self.paths, self.extra, self.clients, self.requests = answer, p, {}, {"apim": None}, 0

        async def get(self, host, path, params=None):
            self.requests += 1
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    for answer, exp, what in ((AccessDenied("apim/datashop/algopack/eq/tradestats: HTML answer (None)"),
                               "TokenRejected", "probe refused too -> TokenRejected (apim refuses everything)"),
                              ({"data.dates": {"columns": ["from", "till"], "data": [["2020-01-03", "2026-09-25"]]},
                                "_marker": "granted"}, "returned", "probe granted -> the AccessDenied stays permanent")):
        try:
            asyncio.run(token_guard(Probe(answer), AccessDenied("apim/datashop/algopack/fo/obstats: HTTP 403")))
            got = "returned"
        except HttpTokenRejected:
            got = "TokenRejected"
        check(got == exp and not (p.state / "stop-apim").exists(),
              f"token_guard after a 403: {what}; the module writes no stop file (the runner does) ({got})")


def test_review2(base: Path) -> None:
    root = base / "review2"
    print("\n== review2: schemas of all 14 AlgoPack datasets in other years (10-row pages, 28 requests) ==")
    text = {"tradetime", "secid", "asset_code", "metric", "alert_type", "reference"}

    async def sample():
        out = {}
        async with Client("apim", rate=2) as c:
            for m, ds in EXPECTED_COLUMNS:
                for d in (("2024-06-14", "2025-06-16") if ds == "alerts" else ("2021-06-15", "2025-06-16")):
                    doc = await c.get(f"/datashop/algopack/{m}/{ds}", {"date": d, "limit": 10})
                    t = block_table(doc, "data")
                    out[(m, ds, d)] = ({f.name: str(f.type) for f in t.schema}, t.num_rows,
                                       (cursor(doc, "data") or {}).get("TOTAL"))
        return out
    smp = asyncio.run(sample())
    for m, ds in EXPECTED_COLUMNS:
        (d1, (s1, n1, tot1)), (d2, (s2, n2, tot2)) = [(k[2], v) for k, v in smp.items() if k[:2] == (m, ds)]
        good = all(t == ("date32[day]" if c == "tradedate" else "timestamp[ms]" if c == "systime" else "string"
                         if c in text else t if t in ("int64", "double") else "?") for c, t in s1.items())
        check(set(s1) == set(s2) == EXPECTED_COLUMNS[(m, ds)] and s1 == s2 and good and n1 and n2,
              f"{m}/{ds}: {d1} (TOTAL {tot1}) and {d2} (TOTAL {tot2}): columns == research §2.5, same types, "
              f"tradedate date32 / systime timestamp / text string / numbers int64|double "
              f"{ {c: (s1.get(c), s2.get(c)) for c in set(s1) | set(s2) if s1.get(c) != s2.get(c)} }")

    print("\n== review2: traded Saturdays, holidays, Sundays, 2-page hi2, first fx day, fx 2024-06-13, alerts ==")
    ap = REGISTRY["algopack"]
    cases = [("eq", "hi2", "2024-04-27"), ("fo", "hi2", "2024-04-27"), ("fx", "hi2", "2024-04-27"),  # working Sat
             ("eq", "hi2", "2022-03-05"),       # traded Saturday of the exchange calendar, AlgoPack empty (eq halted)
             ("eq", "hi2", "2026-09-20"),       # Sunday: eq traded, hi2 has no Sundays
             ("fx", "hi2", "2026-09-19"),       # Saturday: no fx weekend session
             ("fo", "hi2", "2025-05-09"),       # weekday holiday in the weekend-session era
             ("fo", "hi2", "2025-06-16"),       # 2 pages, the page boundary inside one secid's 11 metrics
             ("fx", "orderstats", "2020-01-03"), ("fx", "hi2", "2020-01-03"),                    # first fx day
             ("fx", "tradestats", "2024-06-13"),  # first day after the USD/EUR halt
             ("eq", "alerts", "2025-03-01"),      # first weekend session: AlgoPack has no alerts that day (empty)
             ("eq", "alerts", "2026-09-19")]      # weekend session with events (whole-row key)
    st = State(get_paths(root).state / "tasks.sqlite")
    st.add([ap.task(f"{m}/{ds}/{d}", algopack_priority(m, ds, dt.date.fromisoformat(d)), market=m, dataset=ds,
                    date=d) for m, ds, d in cases])       # tasks as plan() makes them, without 12 data.dates requests
    st.close()
    run_inproc(root, "apim", "algopack")
    ts = tasks(root, "algopack")
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    req = dict(db.execute("SELECT key, requests FROM tasks WHERE dataset='algopack'").fetchall())
    db.close()
    check(all(v[0] == "done" for v in ts.values()),
          f"all review2 tasks done {[(k, v[0], (v[2] or '')[:80]) for k, v in ts.items() if v[0] != 'done']}")

    def f(m, ds, date):
        return lake(root, "algopack", f"market={m}", f"dataset={ds}", f"year={date[:4]}", f"{date}.parquet")

    tabs = {}
    for m, ds, date in [("eq", "hi2", "2024-04-27"), ("fo", "hi2", "2024-04-27"), ("fx", "hi2", "2024-04-27"),
                        ("fo", "hi2", "2025-06-16"), ("fx", "orderstats", "2020-01-03"), ("fx", "hi2", "2020-01-03"),
                        ("fx", "tradestats", "2024-06-13"), ("eq", "alerts", "2026-09-19")]:
        if check(f(m, ds, date).exists(), f"file {m}/{ds}/{date}"):
            tabs[(m, ds, date)] = check_algopack_file(f(m, ds, date), m, ds, date)
            check("schema_diff" not in read_meta(f(m, ds, date)) and ts[f"{m}/{ds}/{date}"][1] == tabs[
                (m, ds, date)].num_rows, f"{m}/{ds}/{date}: columns == research §2.5, task rows == file rows")
    for m, ds, date in [("eq", "hi2", "2024-04-27"), ("fo", "hi2", "2024-04-27"), ("fx", "hi2", "2024-04-27"),
                        ("fo", "hi2", "2025-06-16"), ("fx", "hi2", "2020-01-03")]:
        t = tabs.get((m, ds, date))
        if t is not None:
            k = len(set(t.column("secid").to_pylist()))
            check(t.num_rows == 11 * k and len(set(t.column("metric").to_pylist())) == 11,
                  f"{m}/hi2 {date}: {t.num_rows} rows = 11 metrics x {k} secids")
    t = tabs.get(("fo", "hi2", "2025-06-16"))
    check(t is not None and t.num_rows > 1000 and t.num_rows % 1000 and req.get("fo/hi2/2025-06-16") == 2,
          f"fo/hi2 2025-06-16: {t.num_rows if t else None} rows in 2 pages, the boundary splits a secid's metrics")
    for key, what in (("eq/hi2/2022-03-05", "traded Saturday of the calendar, AlgoPack empty"),
                      ("eq/hi2/2026-09-20", "Sunday (eq traded, hi2 has no Sundays)"),
                      ("fx/hi2/2026-09-19", "Saturday, no fx session"),
                      ("eq/alerts/2025-03-01", "first weekend session: no alerts in the source (tradestats 2 995)")):
        m, ds, date = key.split("/")
        check(ts[key][1] == 0 and not f(m, ds, date).exists() and req.get(key) == 2,
              f"{key} {what}: done, 0 rows, no file, 2 requests = page + health probe ({req.get(key)} req"
              f"{'; before the fix 2022-03-05 had no probe' if date == '2022-03-05' else ''})")
    key = "fo/hi2/2025-05-09"
    n = ts[key][1]
    check((n == 0 and not f("fo", "hi2", "2025-05-09").exists() and req.get(key) == 2)
          or (n > 0 and f("fo", "hi2", "2025-05-09").exists()),
          f"{key} (holiday, weekend-session era): {n} rows, {req.get(key)} requests")
    t = tabs.get(("eq", "alerts", "2026-09-19"))
    if t is not None:
        tt = t.column("tradetime").to_pylist()
        check(all(x.endswith(":00") for x in tt) and t.column("alert_type").null_count == 0
              and min(tt) >= "09:50:00" and max(tt) <= "19:05:00",
              f"eq/alerts 2026-09-19 (weekend session): {t.num_rows} events, minute marks {min(tt)}..{max(tt)}")
    t = tabs.get(("fx", "tradestats", "2024-06-13"))
    if t is not None:
        cny = t.filter(pc.equal(t.column("secid"), "CNYRUB_TOM"))
        s = pc.sum(cny.column("trades")).as_py()
        doc = asyncio.run(direct("iss", "/history/engines/currency/markets/selt/boards/CETS/securities/CNYRUB_TOM",
                                 {"from": "2024-06-13", "till": "2024-06-13"}))
        h = rows(doc, "history")
        nt = h[0].get("NUMTRADES") if h else None
        # a SOURCE gap, not a collection loss (rows == TOTAL above): CETS traded CNYRUB_TOM from 09:00 that day (hourly
        # candles 09:00..18:00), AlgoPack fx bars start at 10:05 -> the 09:00-10:00 trades (~0.15 %) are not in
        # AlgoPack. Equality holds on days AlgoPack covers the whole session (2020-01-03, 2026-09-22).
        check(bool(s) and nt is not None and 0 <= nt - s <= 0.01 * nt and min(cny.column("tradetime").to_pylist())
              == "10:05:00", f"fx/tradestats CNYRUB_TOM 2024-06-13: sum(trades) {s} vs CETS NUMTRADES {nt} "
                             f"(-{(nt or 0) - (s or 0)}: the 09:00-10:00 hour is not in AlgoPack fx that day)")

    print("\n== review2: idempotent re-runs (data days and an empty day) ==")
    again = ["fo/hi2/2025-06-16", "eq/alerts/2026-09-19", "fx/tradestats/2024-06-13"]
    before = {k: pq.read_table(f(*k.split("/"))) for k in again if f(*k.split("/")).exists()}
    meta0 = {k: read_meta(f(*k.split("/"))) for k in before}
    st = State(root / "state" / "tasks.sqlite")
    st.requeue("algopack", [*before, "eq/hi2/2022-03-05"])
    st.close()
    time.sleep(1.1)
    run_inproc(root, "apim", "algopack")
    ts = tasks(root, "algopack")
    for k in before:
        t2, m2 = pq.read_table(f(*k.split("/"))), read_meta(f(*k.split("/")))
        same = t2.replace_schema_metadata(None).equals(before[k].replace_schema_metadata(None))
        live = ("fetched_at", "dates_till")        # dates_till may move during a live session (today)
        rest = {x: y for x, y in m2.items() if x not in live} == {x: y for x, y in meta0[k].items() if x not in live}
        check(same and rest and ts[k][0] == "done" and m2["fetched_at"] != meta0[k]["fetched_at"],
              f"re-run {k}: identical table ({t2.num_rows} rows) and metadata, only fetched_at changed")
    check(ts["eq/hi2/2022-03-05"][:2] == ("done", 0) and not f("eq", "hi2", "2022-03-05").exists(),
          "re-run of an empty day: done, 0 rows, still no file")

    print("\n== review2: plan cost = 1 data.dates request per dataset + 1 per done date in the verify window ==")
    plan(root, "algopack", markets=["fx"], start="2024-06-13", end="2024-06-13", verify_days=3)
    check(LAST_PLAN["requests"] == 5 and sorted(LAST_PLAN["keys"]) == sorted(
        f"fx/{ds}/2024-06-13" for ds in ("tradestats", "obstats", "orderstats", "hi2"))
          and not [x for x in LAST_PLAN["notes"] if "behind" in x or "TOTAL changed" in x],
          f"plan fx 2024-06-13: {LAST_PLAN['requests']} requests (4 data.dates + 1 verify of the done "
          f"fx/tradestats/2024-06-13), 4 tasks, no stall / TOTAL notes {LAST_PLAN['notes']}")

    print("\n== review2: futoi br 2021-02 (working Saturday), usdrubf 2022-12 (first month of a ticker) ==")
    plan(root, "futoi", tickers=["br"], start="2021-02", end="2021-02")
    plan(root, "futoi", tickers=["usdrubf"], start="2022-12", end="2022-12")
    run_inproc(root, "iss", "futoi")
    ft = tasks(root, "futoi")
    check(sorted(ft) == ["br/2021-02", "usdrubf/2022-12"] and all(v[0] == "done" and v[1] for v in ft.values()),
          f"futoi tasks done with rows { {k: v[:2] for k, v in ft.items()} }")
    fb = lake(root, "futoi", "ticker=br", "year=2021", "2021-02.parquet")
    fu = lake(root, "futoi", "ticker=usdrubf", "year=2022", "2022-12.parquet")
    if check(fb.exists() and fu.exists(), "futoi files br/2021-02 and usdrubf/2022-12"):
        tb, tu = pq.read_table(fb), pq.read_table(fu)
        d = tb.column("tradedate").to_pylist()
        keys = list(zip(*[tb.column(c).to_pylist() for c in FUTOI_KEY]))
        check(min(d) >= dt.date(2021, 2, 1) and max(d) <= dt.date(2021, 2, 28) and keys == sorted(keys)
              and dup_count(tb, FUTOI_KEY) == 0 and read_meta(fb)["hosts"] == ["iss"] and tb.num_rows > 3 * FUTOI_CAP,
              f"futoi br 2021-02: {tb.num_rows} rows ({len(set(d))} days, several windows), dates in the month, "
              f"key unique, sorted, anonymous")
        for day in (dt.date(2021, 2, 20), dt.date(2021, 2, 1)):
            doc = asyncio.run(direct("iss", "/analyticalproducts/futoi/securities/br",
                                     {"from": day.isoformat(), "till": day.isoformat()}))
            k = sum(1 for x in d if x == day)
            check(k == len(doc["futoi"]["data"]) and k > 0,
                  f"futoi br {day}{' (working Saturday)' if day.weekday() == 5 else ''}: {k} rows == one-day request")
        doc = asyncio.run(direct("iss", "/analyticalproducts/futoi/securities/br",
                                 {"from": "2026-08-14", "till": "2026-08-14"}))
        s26 = {x.name: str(x.type) for x in block_table(doc, "futoi").schema}
        s21 = {x.name: str(x.type) for x in tb.schema}
        check(s21 == s26 and s21.get("pos") == "int64" and s21.get("trade_session_date") == "date32[day]",
              f"futoi schema 2021 == 2026 {({c: (s21.get(c), s26.get(c)) for c in set(s21) | set(s26) if s21.get(c) != s26.get(c)})}")
        du = sorted(set(tu.column("tradedate").to_pylist()))
        doc = asyncio.run(direct("iss", "/analyticalproducts/futoi/securities/usdrubf",
                                 {"from": "2022-12-30", "till": "2022-12-30"}))
        check(du == [dt.date(2022, 12, 30)] and tu.num_rows == len(doc["futoi"]["data"]) > 0,
              f"futoi usdrubf 2022-12: only the first day {du} ({tu.num_rows} rows == one-day request)")

    print("\n== review2: netflow2 of a non-share ticker ==")
    doc = asyncio.run(direct("iss", "/analyticalproducts/netflow2/securities", {"date": "2013-06-14"}))
    lst = {r["ticker"]: r for r in rows(doc, "netflow2")}
    tk = next((x for x in ("Si", "RI", "USD000UTSTOM", "BR", "EUR_RUB__TOM") if x in lst), None)
    if check(tk is not None, f"netflow2 list 2013-06-14: {len(lst)} tickers, non-share ticker {tk}"):
        plan(root, "netflow2", tickers=[tk])
        run_inproc(root, "iss", "netflow2")
        db = sqlite3.connect(root / "state" / "tasks.sqlite")
        st_, n, r = db.execute("SELECT status, rows, requests FROM tasks WHERE dataset='netflow2' AND key=?",
                               (tk.lower(),)).fetchone()
        db.close()
        fn = lake(root, "netflow2", f"ticker={tk.lower()}", "netflow2.parquet")
        if check(st_ == "done" and fn.exists(), f"netflow2 {tk} done ({st_}, {n} rows, {r} requests)"):
            t = pq.read_table(fn)
            d = t.column("date").to_pylist()
            row = [x for x in t.to_pylist() if x["date"] == dt.date(2013, 6, 14)]
            ref = lst[tk]
            check(d == sorted(set(d)) and n == len(d) and r == math.ceil(n / 1000) + 2 and d[-1] <= dt.date(2023, 7, 14),
                  f"netflow2 {tk}: {n} unique ascending dates {d[0]}..{d[-1]}, {r} requests == ceil(n/1000) + 2")
            check(len(row) == 1 and all(row[0][k.lower()] == v for k, v in ref.items() if k != "date"),
                  f"netflow2 {tk} 2013-06-14 row == the market list's row")


# ── third round of extra checks (2026-09-27) ────────────────────────────────────────────────────────────────────────
class CapFutoi(FakeFutoi):
    """FakeFutoi with a configurable server cap and row order (ascending=True: oldest first); records the windows."""

    def __init__(self, per_day: dict[dt.date, int], cap: int = FUTOI_CAP, ascending: bool = False):
        super().__init__(per_day)
        self.cap, self.ascending, self.windows = cap, ascending, []

    async def get(self, host, path, params=None):
        self.calls += 1
        self.requests += 1
        lo, hi = dt.date.fromisoformat(params["from"]), dt.date.fromisoformat(params["till"])
        self.windows.append((lo, hi))
        data = []
        for d in sorted(self.per_day, reverse=not self.ascending):
            if lo <= d <= hi:
                idx = range(self.per_day[d]) if self.ascending else range(self.per_day[d] - 1, -1, -1)
                data += [[d.isoformat(), f"{i:05d}", "Si", "FIZ", 1, i] for i in idx]
        cols = ["tradedate", "tradetime", "ticker", "clgroup", "sess_id", "seqnum"]
        types = ["date", "string", "string", "string", "int32", "int32"]
        return {"futoi": {"columns": cols, "data": data[:self.cap],
                          "metadata": {c: {"type": t} for c, t in zip(cols, types)}}, "_elapsed": 0.01}


class FakePlan:
    """Offline stand-in for Ctx at plan time: data.dates (`frm`, `till`), cursor probes (TOTAL from `totals`),
    TransientError on the data.dates of the paths in `fail` or on every cursor probe after `fail_after` of them."""

    def __init__(self, paths, state, till: dt.date, frm: str = "2020-01-03", totals: dict | None = None,
                 fail: tuple = (), fail_after: int | None = None):
        self.paths, self.state, self.till, self.frm, self.totals = paths, state, till, frm, totals or {}
        self.fail, self.fail_after = fail, fail_after
        self.clients, self.extra, self.requests, self.probed = {"apim": None}, {}, 0, []

    async def get(self, host, path, params=None):
        self.requests += 1
        if params.get("iss.only") == "data.dates":
            if path.endswith(self.fail):
                raise TransientError(f"apim{path}: HTTP 502 after 7 attempts")
            return {"data.dates": {"columns": ["from", "till"], "data": [[self.frm, self.till.isoformat()]]},
                    "_elapsed": 0.01}
        if self.fail_after is not None and len(self.probed) >= self.fail_after:
            raise TransientError(f"apim{path}: ReadTimeout after 7 attempts")
        self.probed.append(params["date"])
        return {"data.cursor": {"columns": ["INDEX", "TOTAL", "PAGESIZE"],
                                "data": [[0, self.totals.get(params["date"], 0), 1000]]}, "_elapsed": 0.01}


def test_review3_offline(base: Path) -> None:
    print("\n== review3 (offline): futoi cap / order assumptions, repeated AlgoPack page, plan isolation, options ==")
    p = get_paths(base / "review3_offline")
    lo, hi = dt.date(2024, 3, 1), dt.date(2024, 3, 31)
    month = {d: 404 for d in (lo + dt.timedelta(days=i) for i in range(31)) if d.weekday() < 5}

    def per_day(parts) -> dict:
        out = {}
        for d in pa.concat_tables(parts).column("tradedate").to_pylist() if parts else []:
            out[d] = out.get(d, 0) + 1
        return out

    fake = CapFutoi(month)
    got = per_day(asyncio.run(_futoi_walk(fake, "iss", "si", lo, hi)))
    base_calls = fake.calls
    check(got == month, f"futoi walk, cap 1000: all {sum(month.values())} rows of 21 weekdays ({fake.calls} calls)")
    fake = CapFutoi(month, cap=500)
    got = per_day(asyncio.run(_futoi_walk(fake, "iss", "si", lo, hi)))
    check(got == month and any("capped at 500" in x for x in fake.extra.get("notes", [])),
          f"futoi server cap lowered to 500: the cut answer is detected (1 confirmation) and the walk adapts -> all "
          f"{sum(got.values())} rows, {fake.calls} calls (cap 1000: {base_calls}); before the fix: 500 rows, 1 call, "
          f"task done")
    try:
        asyncio.run(_futoi_walk(CapFutoi(month, ascending=True), "iss", "si", lo, hi))
        check(False, "futoi answer oldest-first must raise IncompleteData (before the fix: 1000 of 8484 rows kept)")
    except IncompleteData as e:
        check("newest first" in str(e), f"futoi answer oldest-first -> IncompleteData ({str(e)[:70]})")
    first = {dt.date(2024, 3, d): 404 for d in (27, 28, 29)}                # a ticker's first days: 1212 rows
    fake = CapFutoi(first)
    got = per_day(asyncio.run(_futoi_walk(fake, "iss", "si", lo, hi)))
    check(got == first and fake.calls == 3 and fake.windows == [(lo, hi), (lo, dt.date(2024, 3, 27)),
                                                                   (lo, dt.date(2024, 3, 26))],
          f"a ticker's first month (data from the 27th): the short answer's 26-day gap is confirmed empty with 1 "
          f"request ({fake.calls} calls: {[(a.day, b.day) for a, b in fake.windows]})")
    short = {dt.date(2024, 3, 4): 404, dt.date(2024, 3, 5): 404}            # month starting after a weekend+1 day
    fake = CapFutoi(short)
    got = per_day(asyncio.run(_futoi_walk(fake, "iss", "si", lo, hi)))
    check(got == short and fake.calls == 1 and (dt.date(2024, 3, 4) - lo).days == FUTOI_GAP_DAYS,
          f"first data {FUTOI_GAP_DAYS} days after the window start (weekend + holiday): no confirmation "
          f"({fake.calls} call)")

    # AlgoPack: a server repeating page 1 (start ignored, INDEX echoed) with TOTAL a multiple of the page
    class Repeat(FakeAlgo):
        async def get(self, host, path, params=None):
            if "start" in params and params.get("iss.only") is None:
                doc = await super().get(host, path, {**params, "start": 0})
                doc["data.cursor"]["data"][0][0] = int(params["start"])
                return doc
            return await super().get(host, path, params)
    d = "2024-03-07"
    f = p.lake / "algopack" / "market=xx" / "dataset=tradestats" / "year=2024" / f"{d}.parquet"
    try:
        n = asyncio.run(REGISTRY["algopack"]._run(Repeat(p, 2000, d), Task(
            "algopack", f"xx/tradestats/{d}", "apim", 0, {"market": "xx", "dataset": "tradestats", "date": d})))
        err = f"done with {n} rows"
    except IncompleteData as e:
        err = str(e)
    check("repeated page" in err and not f.exists(),
          f"page 1 repeated with TOTAL 2000 (start ignored, INDEX echoed) -> IncompleteData, no file ({err[:90]}); "
          f"before the fix: done, 2000 rows, 1000 'source' duplicates")

    # plan: a failing dataset does not cancel the others; the verify keeps what it found; options are tolerant
    ap = REGISTRY["algopack"]
    yday = today_msk() - dt.timedelta(days=1)
    st = State(p.state / "tasks.sqlite")
    try:
        fake = FakePlan(p, st, yday, fail=("/fx/obstats",))
        ts = asyncio.run(ap.plan(fake, markets=["fx"], start=(yday - dt.timedelta(days=2)).isoformat(), verify_days=0))
        notes = fake.extra.get("plan_errors", [])
        check(len(ts) == 9 and not [t for t in ts if "/obstats/" in t.key] and any("fx/obstats" in x for x in notes),
              f"data.dates of fx/obstats fails (502): the other 3 fx datasets are planned ({len(ts)} tasks), the "
              f"failure is reported {notes[:1]}; before the fix: the whole plan raised")
        done = [yday - dt.timedelta(days=i) for i in range(1, 6)]
        st.add([Task("algopack", f"fx/hi2/{x.isoformat()}", "apim", 0, {}) for x in done])
        with st.db:
            st.db.execute("UPDATE tasks SET status='done', rows=33 WHERE dataset='algopack'")
        changed = done[-1].isoformat()                             # probed first (keys ascending)
        fake = FakePlan(p, st, yday, totals={x.isoformat(): (34 if x.isoformat() == changed else 33) for x in done},
                        fail_after=2)
        ts = asyncio.run(ap.plan(fake, markets=["fx"], datasets=["hi2"], start=yday.isoformat(), verify_days=7))
        status = dict(st.db.execute("SELECT key, status FROM tasks WHERE dataset='algopack'").fetchall())
        notes = fake.extra.get("plan_errors", [])
        check([t.key for t in ts] == [f"fx/hi2/{yday.isoformat()}"] and status[f"fx/hi2/{changed}"] == "pending"
              and any("stopped after 2 of 5" in x for x in notes),
              f"verify interrupted by a timeout after 2 of 5 dates: the task is still planned, the changed date found "
              f"before the failure is requeued, the stop is reported {[x[:60] for x in notes]}")
        fake = FakePlan(p, st, yday)
        ts = asyncio.run(ap.plan(fake, markets=["EQ", "xx"], datasets=["HI2", "hi3"], start=yday.isoformat(),
                                 verify_days=0))
        notes = fake.extra.get("plan_errors", [])
        check([t.key for t in ts] == [f"eq/hi2/{yday.isoformat()}"] and sum("unknown" in x for x in notes) == 2,
              f"markets=['EQ','xx'], datasets=['HI2','hi3']: eq/hi2 planned, 2 unknown names reported, no KeyError "
              f"({len(ts)} tasks)")
        for tot, first_exp in ((5, "2019-12-02"), (0, "2020-01-03")):
            fake = FakePlan(p, st, dt.date(2020, 1, 10), frm="2019-12-02", totals={"2019-12-02": tot})
            ts = asyncio.run(ap.plan(fake, markets=["eq"], datasets=["tradestats"], verify_days=0))
            keys = sorted(t.key for t in ts)
            check(keys[0] == f"eq/tradestats/{first_exp}" and keys[-1] == "eq/tradestats/2020-01-10"
                  and fake.requests == 2 and any("before the known start" in x for x in fake.extra["plan_errors"]),
                  f"data.dates.from 2019-12-02 (older than the known 2020-01-03), TOTAL there {tot}: planned from "
                  f"{keys[0][-10:]} with 1 probe, reported; before the fix: always capped at 2020-01-03 silently")
    finally:
        st.close()


def test_review3(base: Path) -> None:
    root = base / "review3"
    print("\n== review3: fo/orderstats on a weekend session, holiday 2020-01-07, Saturday session 2026-09-26, "
          "fx working Saturday 2021-02-20 ==")
    ap = REGISTRY["algopack"]
    cases = [("fo", "orderstats", "2026-09-19"),   # weekend session: fo tradestats/obstats have rows, orderstats none
             ("fo", "tradestats", "2020-01-07"),   # Orthodox Christmas: the first weekday holiday of AlgoPack history
             ("eq", "hi2", "2026-09-26"),          # Saturday session: 1 111 rows = 11 x 101 -> 2 pages
             ("eq", "alerts", "2026-09-26"),       # the same Saturday: events, whole-row key
             ("fx", "tradestats", "2021-02-20")]   # the oldest traded Saturday of WORKING_WEEKEND_DAYS (fx)
    st = State(get_paths(root).state / "tasks.sqlite")
    st.add([ap.task(f"{m}/{ds}/{d}", algopack_priority(m, ds, dt.date.fromisoformat(d)), market=m, dataset=ds,
                    date=d) for m, ds, d in cases])
    st.close()
    run_inproc(root, "apim", "algopack")
    ts = tasks(root, "algopack")
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    req = dict(db.execute("SELECT key, requests FROM tasks WHERE dataset='algopack'").fetchall())
    db.close()
    check(all(v[0] == "done" for v in ts.values()),
          f"all review3 tasks done {[(k, v[0], (v[2] or '')[:80]) for k, v in ts.items() if v[0] != 'done']}")

    def f(m, ds, date):
        return lake(root, "algopack", f"market={m}", f"dataset={ds}", f"year={date[:4]}", f"{date}.parquet")

    async def totals(pairs):
        async with Client("apim", rate=2) as c:
            return [(cursor(await c.get(f"/datashop/algopack/{m}/{ds}", {"date": d, "iss.only": "data.cursor"}),
                            "data") or {}).get("TOTAL") for m, ds, d in pairs]
    k = "fo/orderstats/2026-09-19"
    sib, = asyncio.run(totals([("fo", "tradestats", "2026-09-19")]))
    check(ts[k][:2] == ("done", 0) and not f("fo", "orderstats", "2026-09-19").exists() and req.get(k) == 2
          and (sib or 0) > 1000,
          f"{k}: done, 0 rows, no file, 2 requests (page + probe) while fo/tradestats has {sib} rows that day "
          f"(fo/orderstats carries no weekend sessions -- a source gap, docs §6)")
    k = "fo/tradestats/2020-01-07"
    check((ts[k][1] == 0 and not f("fo", "tradestats", "2020-01-07").exists() and req.get(k) == 2)
          or (ts[k][1] > 0 and f("fo", "tradestats", "2020-01-07").exists()),
          f"{k} (holiday): {ts[k][1]} rows, {req.get(k)} requests")
    tabs = {}
    for m, ds, date in [("eq", "hi2", "2026-09-26"), ("eq", "alerts", "2026-09-26"), ("fx", "tradestats", "2021-02-20")]:
        if check(f(m, ds, date).exists(), f"file {m}/{ds}/{date}"):
            tabs[(m, ds, date)] = check_algopack_file(f(m, ds, date), m, ds, date)
            check("schema_diff" not in read_meta(f(m, ds, date)) and ts[f"{m}/{ds}/{date}"][1] == tabs[
                (m, ds, date)].num_rows, f"{m}/{ds}/{date}: columns == research §2.5, task rows == file rows")
    t = tabs.get(("eq", "hi2", "2026-09-26"))
    if t is not None:
        n_sec = len(set(t.column("secid").to_pylist()))
        marks = sorted(set(t.column("tradetime").to_pylist()))
        check(t.num_rows == 11 * n_sec and t.num_rows > 1000 and req.get("eq/hi2/2026-09-26") == 2 and len(marks) == 1,
              f"eq/hi2 2026-09-26 (Saturday): {t.num_rows} rows = 11 x {n_sec} in 2 pages, one time mark {marks}")
    t = tabs.get(("eq", "alerts", "2026-09-26"))
    if t is not None:
        tt = t.column("tradetime").to_pylist()
        check(t.column("alert_type").null_count == 0 and all(x.endswith(":00") for x in tt)
              and "09:50:00" <= min(tt) and max(tt) <= "19:05:00",
              f"eq/alerts 2026-09-26: {t.num_rows} events, minute marks {min(tt)}..{max(tt)}")
    t = tabs.get(("fx", "tradestats", "2021-02-20"))
    if t is not None:
        s = pc.sum(t.filter(pc.equal(t.column("secid"), "USD000UTSTOM")).column("trades")).as_py()
        doc = asyncio.run(direct("iss", "/history/engines/currency/markets/selt/boards/CETS/securities/USD000UTSTOM",
                                 {"from": "2021-02-20", "till": "2021-02-20"}))
        h = rows(doc, "history")
        nt = h[0].get("NUMTRADES") if h else None
        check(bool(s) and nt is not None and 0 <= nt - s <= 0.01 * nt,
              f"fx/tradestats USD000UTSTOM 2021-02-20 (working Saturday): sum(trades) {s} vs CETS NUMTRADES {nt}")
        doc = asyncio.run(direct("apim", "/datashop/algopack/fx/tradestats", {"date": "2026-09-25", "limit": 10}))
        s26 = {x.name: str(x.type) for x in block_table(doc, "data").schema}
        s21 = {x.name: str(x.type) for x in t.schema}
        check(s21 == s26, f"fx/tradestats schema 2021-02-20 == 2026-09-25 (names and types) "
                          f"{ {c: (s21.get(c), s26.get(c)) for c in set(s21) | set(s26) if s21.get(c) != s26.get(c)} }")

    print("\n== review3: idempotent re-runs ==")
    again = [x for x in ("fx/tradestats/2021-02-20", "eq/hi2/2026-09-26") if f(*x.split("/")).exists()]
    before = {x: pq.read_table(f(*x.split("/"))) for x in again}
    meta0 = {x: read_meta(f(*x.split("/"))) for x in again}
    st = State(root / "state" / "tasks.sqlite")
    st.requeue("algopack", again + ["fo/orderstats/2026-09-19"])
    st.close()
    time.sleep(1.1)
    run_inproc(root, "apim", "algopack")
    ts = tasks(root, "algopack")
    for x in again:
        t2, m2 = pq.read_table(f(*x.split("/"))), read_meta(f(*x.split("/")))
        live = ("fetched_at", "dates_till")
        check(t2.replace_schema_metadata(None).equals(before[x].replace_schema_metadata(None)) and ts[x][0] == "done"
              and {a: b for a, b in m2.items() if a not in live} == {a: b for a, b in meta0[x].items() if a not in live}
              and m2["fetched_at"] != meta0[x]["fetched_at"],
              f"re-run {x}: identical table ({t2.num_rows} rows), same path and metadata, only fetched_at changed")
    check(ts["fo/orderstats/2026-09-19"][:2] == ("done", 0) and not f("fo", "orderstats", "2026-09-19").exists(),
          "re-run of the empty weekend day: done, 0 rows, still no file")

    print("\n== review3: futoi gldrubf 2023-07 (the ticker's first month, futoi.dates.from 2023-07-11) ==")
    plan(root, "futoi", tickers=["gldrubf"], start="2023-07", end="2023-07")
    run_inproc(root, "iss", "futoi")
    ft = tasks(root, "futoi")
    db = sqlite3.connect(root / "state" / "tasks.sqlite")
    freq = dict(db.execute("SELECT key, requests FROM tasks WHERE dataset='futoi'").fetchall())
    db.close()
    fg = lake(root, "futoi", "ticker=gldrubf", "year=2023", "2023-07.parquet")
    if check(ft.get("gldrubf/2023-07", ("",))[0] == "done" and fg.exists(), f"futoi gldrubf/2023-07 done {ft}"):
        tg = pq.read_table(fg)
        d = tg.column("tradedate").to_pylist()
        per = {}
        for x in d:
            per[x] = per.get(x, 0) + 1
        keys = list(zip(*[tg.column(c).to_pylist() for c in FUTOI_KEY]))
        doc = asyncio.run(direct("iss", "/analyticalproducts/futoi/securities/gldrubf",
                                 {"from": "2023-07-11", "till": "2023-07-11"}))
        first_from = (rows(doc, "futoi.dates") or [{}])[0].get("from")
        check(min(d) == dt.date(2023, 7, 11) and first_from == "2023-07-11" and max(d) <= dt.date(2023, 7, 31)
              and per[dt.date(2023, 7, 11)] == len(doc["futoi"]["data"]) > 0 and keys == sorted(keys)
              and dup_count(tg, FUTOI_KEY) == 0 and read_meta(fg)["hosts"] == ["iss"],
              f"futoi gldrubf 2023-07: {tg.num_rows} rows {min(d)}..{max(d)} (futoi.dates.from {first_from}), "
              f"first day {per.get(dt.date(2023, 7, 11))} rows == one-day request, key unique, sorted, anonymous")
        # the live walk made exactly the requests of the simulated walk over the same day sizes -- including the ONE
        # confirmation that the 10 days before 2023-07-11 are empty (FUTOI_GAP_DAYS)
        sim = CapFutoi(per)
        asyncio.run(_futoi_walk(sim, "iss", "gldrubf", dt.date(2023, 7, 1), dt.date(2023, 7, 31)))
        check(freq.get("gldrubf/2023-07") == sim.calls and sim.windows[-1] == (dt.date(2023, 7, 1),
                                                                             dt.date(2023, 7, 10)),
              f"futoi gldrubf 2023-07: {freq.get('gldrubf/2023-07')} live requests == {sim.calls} of the simulated "
              f"walk, the last one confirming 2023-07-01..10 empty")

    print("\n== review3: unknown tickers get the parent list back -- never written ==")
    p = get_paths(root)

    async def run_one(ds_name: str, t: Task):
        st_ = State(p.state / "tasks.sqlite")
        clients = {"iss": Client("iss", rate=2), "apim": Client("apim", rate=2)}
        ctx = Ctx(p, st_, clients)
        try:
            return await REGISTRY[ds_name].run(ctx, t), ctx.requests
        except IncompleteData as e:
            return e, ctx.requests
        finally:
            for c in clients.values():
                await c.aclose()
            st_.close()
    res, n = asyncio.run(run_one("netflow2", Task("netflow2", "zzzz", "iss", 0, {"ticker": "zzzz"})))
    check((isinstance(res, IncompleteData) or res == 0) and not lake(root, "netflow2", "ticker=zzzz").exists(),
          f"netflow2 unknown ticker (the path answers the whole market list of 2023-07-14): IncompleteData, no file "
          f"({n} requests: {str(res)[:70]})")
    res, n = asyncio.run(run_one("futoi", Task("futoi", "zzzz/2024-03", "iss", 0,
                                               {"ticker": "zzzz", "year": 2024, "month": 3})))
    check((isinstance(res, IncompleteData) or res == 0) and not lake(root, "futoi", "ticker=zzzz").exists(),
          f"futoi unknown ticker 2024-03: {'IncompleteData' if isinstance(res, IncompleteData) else f'{res} rows'}, "
          f"no file ({n} requests)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    ap.add_argument("--only", default=None,
                    help="comma list of: algopack,futoi,netflow2,guards,offline,review,review_futoi,"
                         "review2_offline,review2,review3_offline,review3")
    a = ap.parse_args()
    base = Path(a.root) if a.root else Path(tempfile.mkdtemp(prefix="moexdata_test_algopack_"))
    root, planonly = base / "main", base / "planonly"
    only = set(a.only.split(",")) if a.only else {"algopack", "futoi", "netflow2", "guards", "offline", "review",
                                                  "review_futoi", "review2_offline", "review2", "review3_offline",
                                                  "review3"}
    wipe = [(root, {"algopack", "futoi", "netflow2"}), (planonly, {"algopack", "futoi", "netflow2"}),
            (base / "guard", {"guards"}), (base / "offline", {"offline"}), (base / "review", {"review"}),
            (base / "review_futoi", {"review_futoi"}), (base / "review2_offline", {"review2_offline"}),
            (base / "review2", {"review2"}), (base / "review3_offline", {"review3_offline"}),
            (base / "review3", {"review3"})]
    for p, sections in wipe:                                   # only the roots of the sections that run
        if p.exists() and only & sections:
            shutil.rmtree(p)
    print(f"scratch base: {base} (sections {sorted(only)})")
    if "offline" in only:
        test_offline(base)
    if "guards" in only:
        test_guards(base)
    if "algopack" in only:
        test_algopack(root, planonly)
    if "futoi" in only:
        test_futoi(root, planonly)
    if "netflow2" in only:
        test_netflow2(root, planonly)
    if "review" in only:
        test_review(base)
    if "review_futoi" in only:
        test_review_futoi(base)
    if "review2_offline" in only:
        test_review2_offline(base)
    if "review2" in only:
        test_review2(base)
    if "review3_offline" in only:
        test_review3_offline(base)
    if "review3" in only:
        test_review3(base)
    print(f"\n{'PASS' if not FAILS else 'FAIL'}: {len(FAILS)} failed checks")
    for f in FAILS:
        print("  -", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
