"""Test of moexdata/daily.py (the daily / post / weekly / monthly / snapshot planner). Plain script: exit code 0 = pass.

    .venv/Scripts/python.exe moex_data/tests/test_daily.py [--offline]

Part 1 (offline, no HTTP): periods, calendar, windows, the classification of every mode on fake datasets registered
only inside this process, the exact queue diff, QA from quality results, 'unknown dataset' repair.
Part 2 (live, ~150-250 requests at 2 req/s, a few with the token if MOEX_TOKEN is set): a mini "backfill" state on a
scratch root (listing of shares, history months, totals, ticks days, candle tasks, AlgoPack days), then
    dry run          -> the queue and kv are byte-identical, the report lists exactly what the real run then does;
    real run         -> the window's month / day tasks are pending in the daily band with fresh params (hi = D),
                        older periods untouched, missing tick days added, a stale-split candle task forced (full=true),
                        a new split reported as an event;
    lane iss         -> the requeued currency/index month is re-run and its Parquet checked against the cursor TOTALs;
    second run       -> D already processed: window items skipped, nothing requeued twice;
    snapshots job    -> dry run of slot 0030 adds the forward-only snapshot tasks ahead of the daily band (no duplicate
                        fwd_specs); slot 1910 plans the FORTS/options checkpoint on Sat/Sun only.
Offline also: the snapshot slot table of docs/datasets/forward.md §5 and the weekday filter.
Part 3 (extra checks; own root MOEX_TEST_REVIEW_ROOT or agent_tests/review-daily/root_review; ~60 requests):
    offline  a 90-day window is not cut by the 62-day catch-up cap; atomic requeue (a lane claiming between two queue
             writes sees the fresh params); a pending full=true survives a bump; QA re-runs are whole-period
             (full=true) over old + new quality layouts; candles: a task parked by the weekly sweep is bumped, a
             leftover full is dropped, split files are re-fetched whole exactly once (pending and tail-refreshed ones
             too); events are not duplicated;
    live     D = 2026-01-06 over the new-year holidays (Y = Jan 7 holiday, catch-up from Dec 29): bonds/index history
             Dec + Jan requeued with hi = D, Nov untouched; tick days Jan 1..7 added, the 0-row trading day retried,
             the 0-row holiday final; SBER 2025 + 2026 candle files re-run, 2024 not; a dry run leaves every lake/state
             file byte-identical; the same D again changes nothing (idempotent); FORTS traded set == cursor TOTAL
             (2026-01-06, 2014-01-09); a broken quality file does not abort the run.
Root: env MOEX_TEST_ROOT or the scratch folder under agent_tests below (wiped at start). Never the real data root.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from moexdata import daily
from moexdata.blocks import block_table, cursor
from moexdata.config import paths as get_paths, token
from moexdata.datasets import REGISTRY, Ctx
from moexdata.datasets.base import Dataset
from moexdata.http import Client
from moexdata.runner import run_lane, setup_logging
from moexdata.state import State, Task

DEFAULT_ROOT = (r"<home>\AppData\Local\Temp"
                r"\agent_tests\daily\root")
ROOT = Path(os.environ.get("MOEX_TEST_ROOT", DEFAULT_ROOT)).resolve()
if str(ROOT).lower().startswith("d:\\moex_data"):
    sys.exit("refusing to run the test on the real data root")

FAIL: list[str] = []
REQ = {"test": 0}
OLD = "2026-01-02T00:00:00+00:00"          # "fetched long ago" timestamp for simulated backfill tasks


def check(cond, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAIL.append(msg)


def in_band(p: float) -> bool:
    return daily.BAND_LO <= p < daily.BAND_HI


# ══ part 1: offline ════════════════════════════════════════════════════════════════════════════════════════════════
class _Fake(Dataset):
    lane = "iss"
    host = "iss"
    calls: list = []

    def __init__(self):
        self.calls = []


class FakeMonth(_Fake):
    """Month tasks m/YYYY-MM with params year, month, hi (like history): plan(start, end) -> months of [start, end]."""
    name = "t_month"

    async def plan(self, ctx, start=None, end=None, **_):
        self.calls.append({"start": start, "end": end})
        lo = dt.date.fromisoformat(start) if start else dt.date(2026, 7, 1)
        hi = dt.date.fromisoformat(end) if end else dt.date(2026, 9, 25)
        out, y, m = [], lo.year, lo.month
        while (y, m) <= (hi.year, hi.month):
            out.append(self.task(f"m/{y:04d}-{m:02d}", 1e9 + (2100 - y) * 100 + (13 - m), year=y, month=m, hi=end))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out


class FakeReplan(_Fake):
    """Day tasks r/YYYY-MM-DD; plan() requeues r/2026-09-24 and r/2026-08-01 itself (like refresh_days options)."""
    name = "t_replan"

    async def plan(self, ctx, refresh_days=0, **_):
        self.calls.append({"refresh_days": refresh_days})
        if refresh_days:
            ctx.state.requeue(self.name, ["r/2026-09-24", "r/2026-08-01"])
        return [self.task(f"r/2026-09-{d:02d}", 2e9 + d, date=f"2026-09-{d:02d}", v="fresh") for d in range(21, 26)]


class FakeAll(_Fake):
    name = "t_all"

    async def plan(self, ctx, **_):
        return [self.task("snap/a", 5, item="a"), self.task("snap/b", 6, item="b")]


class FakeFwd(_Fake):
    name = "t_fwd"

    async def plan(self, ctx, **_):
        return [self.task("f/2026-09-24", -2e9 + 1, date="2026-09-24"), self.task("f/2026-09-25", -2e9 + 2,
                                                                                  date="2026-09-25")]


def _state_dump(path: Path) -> str:
    con = sqlite3.connect(path)
    try:
        rows = con.execute("SELECT dataset, key, lane, priority, params, status, attempts, rows, requests, error, "
                           "not_before, updated FROM tasks ORDER BY dataset, key").fetchall()
        kv = con.execute("SELECT k, v FROM kv ORDER BY k").fetchall()
    finally:
        con.close()
    return hashlib.sha256(json.dumps([rows, kv], default=str).encode()).hexdigest()


def _set(state: State, dataset: str, keys, status: str = "done", updated: str = OLD, rows: int | None = 100) -> None:
    keys = list(keys)
    with state.db:
        state.db.executemany("UPDATE tasks SET status=?, updated=?, rows=?, requests=3 WHERE dataset=? AND key=?",
                             [(status, updated, rows, dataset, k) for k in keys])


def _row(state: State, dataset: str, key: str):
    r = state.db.execute("SELECT status, priority, params, updated FROM tasks WHERE dataset=? AND key=?",
                         (dataset, key)).fetchone()
    return None if r is None else {"status": r[0], "priority": r[1], "params": json.loads(r[2]), "updated": r[3]}


async def offline(tmp: Path) -> None:
    print("== offline")
    # -- periods, resolver ---------------------------------------------------------------------------------------
    tp = daily.task_period
    check(tp("stock/shares/2026-09", {"year": 2026, "month": 9}) == (dt.date(2026, 9, 1), dt.date(2026, 9, 30)),
          "period: month from params")
    check(tp("bonds/2026-09-24", {"date": "2026-09-24"}) == (dt.date(2026, 9, 24),) * 2, "period: day from params")
    check(tp("stock/shares/ALL/SBER/1/2026", {"year": 2026}) == (dt.date(2026, 1, 1), dt.date(2026, 12, 31)),
          "period: year from params")
    check(tp("COTF/USDRUB", {"from": "2024-06-11", "till": "2025-12-12"}) == (dt.date(2024, 6, 11),
                                                                              dt.date(2025, 12, 12)),
          "period: from/till (otcindices series)")
    check(tp("recent/2026-09-26", {"lo": "2026-09-19"}) == (dt.date(2026, 9, 26),) * 2, "period: date in the key")
    check(tp("x/2026-09", {}) == (dt.date(2026, 9, 1), dt.date(2026, 9, 30)) and tp("snapshot", {}) is None,
          "period: month in the key; undated key")
    # -- calendar ------------------------------------------------------------------------------------------------
    cal = daily.Calendar(exceptions={dt.date(2026, 11, 4): False, dt.date(2026, 11, 7): True})
    check(cal.last_on_or_before(dt.date(2026, 9, 27)) == dt.date(2026, 9, 25), "calendar: Sunday -> Friday")
    check(cal.back(dt.date(2026, 9, 29), 4) == dt.date(2026, 9, 23), "calendar: 4 trading days back over a weekend")
    check(cal.next(dt.date(2026, 11, 3)) == dt.date(2026, 11, 5), "calendar: holiday skipped")
    check(cal.is_td(dt.date(2026, 11, 7)), "calendar: working Saturday")
    ld = daily.last_day_of
    check(ld(cal, dt.date(2026, 9, 25), dt.date(2026, 9, 26)) == dt.date(2026, 9, 25), "Y: Saturday run -> Friday")
    check(ld(cal, dt.date(2026, 9, 25), dt.date(2026, 9, 27)) == dt.date(2026, 9, 26), "Y: Sunday run -> Saturday")
    check(ld(cal, dt.date(2026, 9, 25), dt.date(2026, 9, 28)) == dt.date(2026, 9, 27), "Y: Monday run -> Sunday")
    check(ld(cal, dt.date(2026, 9, 28), dt.date(2026, 9, 29)) == dt.date(2026, 9, 28), "Y: Tuesday run -> Monday")

    p = get_paths(tmp)
    state = State(p.state / "tasks.sqlite")
    D = dt.date(2026, 9, 25)
    env = daily.Env(p, state, {}, cal, dt.date(2026, 9, 26), D, D, None, False, "daily")
    it = daily.Item("x", ["t_month"], back=4)
    check(env.window(it) == (dt.date(2026, 9, 21), D), "window: D-4 trading days")
    env.last_D = dt.date(2026, 9, 10)
    check(env.window(it) == (dt.date(2026, 9, 11), D), "window: catch-up after missed runs starts at last_D+1")
    env.last_D = None
    check(env.window(daily.Item("x", ["t"], window="prev_month")) == (dt.date(2026, 8, 1), dt.date(2026, 8, 31)),
          "window: previous month")
    check(daily._resolve({"a": "@D-7", "b": ["@Y"], "c": "@SLOT", "d": 5}, env) ==
          {"a": "2026-09-18", "b": ["2026-09-25"], "c": "", "d": 5}, "opts resolver (@D-7, @Y, @SLOT)")

    # -- fake datasets (registered only in this process) ----------------------------------------------------------
    fakes = [FakeMonth(), FakeReplan(), FakeAll(), FakeFwd()]
    for f in fakes:
        REGISTRY[f.name] = f
    try:
        fm = fakes[0]
        # simulated backfill: months 07..09 done, month 10 unknown; replan days 21..24 + 08-01 exist
        state.add(await fm.plan(Ctx(p, state, {}), start="2026-07-01", end="2026-09-26"))
        _set(state, "t_month", ["m/2026-07", "m/2026-08", "m/2026-09"])
        state.add([Task("t_replan", k, "iss", 2e9, {"date": k[2:], "v": "old"})
                   for k in ["r/2026-09-21", "r/2026-09-22", "r/2026-09-23", "r/2026-09-24", "r/2026-08-01"]])
        _set(state, "t_replan", ["r/2026-09-21", "r/2026-09-23", "r/2026-09-24", "r/2026-08-01"])
        _set(state, "t_replan", ["r/2026-09-23"], status="failed")
        state.add([Task("t_all", "snap/a", "iss", 5, {"item": "a"}), Task("t_fwd", "f/2026-09-24", "iss", -2e9, {})])
        _set(state, "t_all", ["snap/a"])
        _set(state, "t_fwd", ["f/2026-09-24"])
        diff = daily.QueueDiff(state.db)

        res = await daily.run_item(env, daily.Item("win", ["t_month"], back=2, inject="month"), 3)
        check(res[0]["status"] == "ok" and fm.calls[-1] == {"start": "2026-09-01", "end": "2026-09-25"},
              f"window: plan(start=<month start>, end=D) ({fm.calls[-1]})")
        r9, r8 = _row(state, "t_month", "m/2026-09"), _row(state, "t_month", "m/2026-08")
        check(r9["status"] == "pending" and in_band(r9["priority"]) and r9["params"]["hi"] == "2026-09-25",
              "window: the month of the window is requeued into the daily band with fresh params (hi = D)")
        check(r8["status"] == "done" and r8["priority"] > 0, "window: an older month is left alone")
        check(r9["priority"] == daily.DAILY_BASE + 3 * daily.ITEM_STEP, "priority = DAILY_BASE + rank * 1e6 + i")

        res = await daily.run_item(env, daily.Item("rep", ["t_replan"], mode="replan", opts={"refresh_days": 3}), 4)
        rr = {k: _row(state, "t_replan", k) for k in
              ["r/2026-09-21", "r/2026-09-22", "r/2026-09-23", "r/2026-09-24", "r/2026-09-25", "r/2026-08-01"]}
        check(rr["r/2026-09-24"]["status"] == "pending" and in_band(rr["r/2026-09-24"]["priority"]) and
              rr["r/2026-09-24"]["params"]["v"] == "fresh", "replan: a task the plan requeued -> daily band, fresh "
                                                            "params")
        check(rr["r/2026-09-25"] and in_band(rr["r/2026-09-25"]["priority"]), "replan: a new task of the window -> "
                                                                              "daily band")
        check(rr["r/2026-09-22"]["status"] == "pending" and rr["r/2026-09-22"]["priority"] == 2e9,
              "replan: a pending task outside the window keeps its priority")
        check(rr["r/2026-09-23"]["status"] == "pending" and in_band(rr["r/2026-09-23"]["priority"]),
              "replan: a failed task of the window is retried in the daily band")
        check(rr["r/2026-09-21"]["status"] == "done", "replan: done tasks are re-run only if the plan says so")
        check(rr["r/2026-08-01"]["status"] == "pending" and in_band(rr["r/2026-08-01"]["priority"]) and
              rr["r/2026-08-01"]["params"]["v"] == "old",
              "replan: a task requeued by the plan but not returned -> daily band, own params kept")
        check(res[0]["plan_requeued"] == 2 and res[0]["new"] == 1, f"replan counters {res[0]}")

        await daily.run_item(env, daily.Item("all", ["t_all"], mode="all"), 5)
        check(_row(state, "t_all", "snap/a")["status"] == "pending" and _row(state, "t_all", "snap/b") is not None,
              "all: snapshot requeued + new one added")
        await daily.run_item(env, daily.Item("fwd", ["t_fwd"], mode="extend", band="own", planned_only=False), 6)
        f24, f25 = _row(state, "t_fwd", "f/2026-09-24"), _row(state, "t_fwd", "f/2026-09-25")
        check(f24["status"] == "done" and f25 and f25["priority"] < -1.9e9,
              "extend/own: existing kept, new added with its own (forward) priority")
        res = await daily.run_item(env, daily.Item("unk", ["no_such_dataset"]), 7)
        check(res[0]["status"] == "missing", "unregistered dataset -> skipped by name")
        _set(state, "t_month", ["m/2026-09"])
        res = await daily.run_item(env, daily.Item("cap", ["t_month"], back=2, inject="month", cap=0), 8)
        check(res[0]["status"] == "capped" and _row(state, "t_month", "m/2026-09")["status"] == "done",
              "cap: more tasks than cap -> nothing re-run")
        state.add([Task("t_month", "m/2020-01", "iss", 1e9, {"year": 2020, "month": 1})])
        res = await daily.run_item(env, daily.Item("po", ["t_month"]), 9)
        check(res[0]["status"] == "ok", "planned_only: dataset with tasks is processed")

        rep = daily.QueueDiff.report(diff.changes())
        check(rep.get("t_month", {}).get("requeued") == 1 and rep["t_replan"]["requeued"] == 3 and
              rep["t_replan"]["added"] == 1 and rep["t_replan"].get("bumped") == 0,
              f"queue diff: exact counts ({ {k: (v['added'], v['requeued'], v['bumped']) for k, v in rep.items()} })")
        diff.close()

        # -- QA from quality results ----------------------------------------------------------------------------
        state.add([Task("ticks", "bonds/2026-09-24", "ticks", 5, {"market": "bonds", "date": "2026-09-24"}),
                   Task("ticks", "bonds/2026-09-23", "ticks", 5, {"market": "bonds", "date": "2026-09-23"})])
        _set(state, "ticks", ["bonds/2026-09-24", "bonds/2026-09-23"])
        _set(state, "ticks", ["bonds/2026-09-23"], updated="2099-01-01T00:00:00+00:00")   # re-ran after the check
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        qpath = getattr(sys.modules.get(type(REGISTRY["verify"]).__module__), "quality_path", None) \
            if "verify" in REGISTRY else None
        qf = (qpath(p.lake, "ticks_vs_history", "stock", "bonds", 2026, "2026-09") if qpath else
              p.lake / "quality" / "check_name=ticks_vs_history" / "market=stock.bonds" / "year=2026" /
              "2026-09.parquet")
        check("check_name=" in qf.as_posix(), f"qa: reads the layout verify writes ({qf.parent.parent.parent.name})")
        qf.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist([
            {"date": dt.date(2026, 9, 24), "status": "fail", "requeue_dataset": "ticks",
             "requeue_keys": ["bonds/2026-09-24"], "checked_at": now},
            {"date": dt.date(2026, 9, 23), "status": "missing", "requeue_dataset": "ticks",
             "requeue_keys": ["bonds/2026-09-23"], "checked_at": now},
            {"date": dt.date(2026, 9, 22), "status": "ok", "requeue_dataset": None, "requeue_keys": None,
             "checked_at": now}],
            schema=pa.schema([("date", pa.date32()), ("status", pa.string()), ("requeue_dataset", pa.string()),
                              ("requeue_keys", pa.list_(pa.string())), ("checked_at", pa.timestamp("ms"))])), qf)
        q = daily.qa_step(env, 10)
        r24 = _row(state, "ticks", "bonds/2026-09-24")
        check(q["requeued"] == {"ticks": 1} and r24["status"] == "pending" and in_band(r24["priority"]),
              f"qa: failed check -> task requeued into the daily band ({q['requeued']})")
        check(_row(state, "ticks", "bonds/2026-09-23")["status"] == "done" and q["waiting"] == 1,
              "qa: a task that re-ran after the check waits for the next verify")
        q2 = daily.qa_step(env, 10)
        check(not q2["requeued"], "qa: not requeued twice on the same day / while pending")
        state.kv_set("daily.qa_attempts", {"ticks|bonds/2026-09-24": [daily.QA_MAX_ATTEMPTS, "2026-09-01"]})
        _set(state, "ticks", ["bonds/2026-09-24"])
        env.dry = False
        q3 = daily.qa_step(env, 10)
        inc = p.logs / "daily" / "incidents.log"
        check(daily.QA_MAX_ATTEMPTS == 6 and q3["incidents"] == 1 and inc.exists() and
              "bonds/2026-09-24" in inc.read_text(encoding="utf-8"),
              "qa: after 6 re-runs (BACKFILL_PLAN §6.4) -> incident log, no more requeues")
        # -- unknown dataset repair ------------------------------------------------------------------------------
        state.add([Task("t_all", "snap/c", "iss", 5, {})])
        with state.db:
            state.db.execute("UPDATE tasks SET status='failed', error='AccessDenied: unknown dataset t_all' "
                             "WHERE dataset='t_all' AND key='snap/c'")
        fx = daily.fix_unknown(env)
        check(fx == {"t_all": 1} and _row(state, "t_all", "snap/c")["status"] == "pending",
              "failed 'unknown dataset' tasks of a stale lane are requeued")
    finally:
        for f in fakes:
            REGISTRY.pop(f.name, None)
        state.close()
    # -- configuration override ----------------------------------------------------------------------------------
    items = daily.effective_items({"items": [{"id": "totals", "back": 7}, {"id": "extra", "datasets": ["x"]}],
                                   "disable": ["candles"]})
    ids = [i.id for i in items]
    check(next(i for i in items if i.id == "totals").back == 7 and "extra" in ids and "candles" not in ids,
          "daily_jobs.json: override, add, disable")
    # -- snapshot slots (docs/datasets/forward.md §5) and weekday filter ----------------------------------------------
    sat, tue = dt.date(2026, 9, 26), dt.date(2026, 9, 29)

    def ids(slot, day):
        sel, off = daily.select_items(daily.ITEMS, ["snapshots"], None, slot, day)
        return [i.id for i in sel], off
    check(ids("2357", tue)[0] == ["snap_session"], f"slot 23:57: finished session trades + index values {ids('2357', tue)}")
    check(ids("0030", tue)[0] == ["snap_session", "snap_markets", "snap_cbr", "snap_calendar"],
          f"slot 00:30: fallback trades + market snapshots + CBR + calendar, no fwd_specs {ids('0030', tue)}")
    check(ids("1910", sat)[0] == ["snap_session", "snap_checkpoint"] and ids("1910", tue) ==
          (["snap_session"], ["snap_checkpoint"]), "slot 19:10: FORTS/options checkpoint only on Sat/Sun")
    check(ids("1030", tue)[0] == ["snap_session"] and ids("0630", tue)[0] == ["snap_specs"] and
          ids("1930", tue)[0] == ["snap_cbr"], "slots 10:30 / 06:30 / 19:30")
    ck = next(i for i in daily.ITEMS if i.id == "snap_checkpoint")
    check(ck.opts == {"checkpoint": True, "markets": ["forts", "options"]}, "checkpoint opts as in forward.md §5")
    names = {n for it in daily.ITEMS for n in it.datasets}
    core = ["listing", "refdata", "history", "history_weekend", "totals", "ticks", "candles", "algopack",
            "futoi_recent", "bond_yields", "zcyc", "bondization", "index_daily", "index_weights", "verify"]
    check(all(n in names for n in core), "the job table covers the core datasets")
    extra = sorted(n for n in REGISTRY if n not in names and n != "netflow2")
    print(f"  note: registered datasets the job table does not reference: {extra or 'none'}")


# ══ part 2: live ═══════════════════════════════════════════════════════════════════════════════════════════════════
async def prepare(p, D: dt.date) -> dict:
    """A mini backfill state: what the collector would have after the backfill ran until two days ago."""
    st = State(p.state / "tasks.sqlite")
    info: dict = {}
    async with Client("iss", rate=2) as c:
        clients = {"iss": c}
        ctx = Ctx(p, st, clients)
        # listing of shares only (run below) -- the listing diff baseline and the candle universe need it
        lst = [t for t in await REGISTRY["listing"].plan(ctx) if t.key == "stock/shares"]
        st.add(lst)
        m0 = (D.replace(day=1) - dt.timedelta(days=1)).replace(day=1)             # previous month
        hist = await REGISTRY["history"].plan(ctx, markets=["currency/index", "stock/shares", "futures/forts"],
                                              start=m0.isoformat(), end=(D - dt.timedelta(days=3)).isoformat())
        st.add(hist)
        _set(st, "history", [t.key for t in hist])
        tot = await REGISTRY["totals"].plan(ctx, start=m0.isoformat())
        st.add(tot)
        _set(st, "totals", [t.key for t in tot])
        tk = await REGISTRY["ticks"].plan(ctx, markets=["bonds"], start=(D - dt.timedelta(days=10)).isoformat(),
                                          end=(D - dt.timedelta(days=3)).isoformat())
        st.add(tk)
        _set(st, "ticks", [t.key for t in tk])
        info["hist_keys"] = [t.key for t in hist]
        # the latest split: a candle task fetched before it must be forced, and it must show up as a new event
        doc = await c.get("/statistics/engines/stock/splits")
        REQ["test"] += 1 + ctx.requests
        sp = sorted((r for r in block_table(doc, "splits").to_pylist() if r["tradedate"] <= D),
                    key=lambda r: r["tradedate"])[-1]
        info["split"] = (sp["secid"], sp["tradedate"])
        before = (dt.datetime.combine(sp["tradedate"], dt.time()) - dt.timedelta(days=30)).replace(
            tzinfo=dt.timezone.utc).isoformat(timespec="seconds")
        ck = [Task("candles", f"stock/shares/ALL/{sp['secid']}/60/{sp['tradedate'].year}", "iss", 2e9,
                   {"engine": "stock", "market": "shares", "board": None, "secid": sp["secid"], "interval": 60,
                    "year": sp["tradedate"].year}),
              Task("candles", f"stock/shares/ALL/SBER/1/{D.year}", "iss", 1.5e9,
                   {"engine": "stock", "market": "shares", "board": None, "secid": "SBER", "interval": 1,
                    "year": D.year}),
              Task("candles", f"stock/shares/ALL/NOSUCHSEC/1/{D.year}", "iss", 1.5e9,
                   {"engine": "stock", "market": "shares", "board": None, "secid": "NOSUCHSEC", "interval": 1,
                    "year": D.year})]
        st.add(ck)
        _set(st, "candles", [ck[0].key], updated=before)
        _set(st, "candles", [ck[1].key, ck[2].key], rows=150000)
        info["candle_keys"] = [t.key for t in ck]
        seen = [f"{r['secid']}|{r['tradedate']}" for r in block_table(doc, "splits").to_pylist()
                if (r["secid"], r["tradedate"]) != info["split"]]
        st.kv_set("daily.splits_seen", seen)
    if token():
        async with Client("apim", rate=2) as a, Client("iss", rate=2) as c:
            ctx = Ctx(p, st, {"iss": c, "apim": a})
            ap = await REGISTRY["algopack"].plan(ctx, markets=["fx"], datasets=["tradestats"],
                                                 start=(D - dt.timedelta(days=8)).isoformat(),
                                                 end=(D - dt.timedelta(days=3)).isoformat(), verify_days=0)
            st.add(ap)
            _set(st, "algopack", [t.key for t in ap])
            info["algopack"] = [t.key for t in ap]
            REQ["test"] += ctx.requests
    st.close()
    # the collector's own lane fetches the shares listing (a few pages)
    await run_lane("iss", 2, 1, ["listing"], str(p.root))
    return info


def _conf(p) -> None:
    """Keep the live test small: no forward-only planning (15+ requests per run), one AlgoPack item."""
    (p.root / "daily_jobs.json").write_text(json.dumps({
        "disable": ["forward_safety", "algopack_fo_orderstats", "algopack_catchup", "bars_from_ticks",
                    "verify_ticks", "snap_session"]}), encoding="utf-8")


async def live() -> None:
    print("== live")
    if ROOT.exists():
        shutil.rmtree(ROOT)
    p = get_paths(ROOT)
    setup_logging(p.logs / "test.log")
    _conf(p)
    async with Client("iss", rate=2) as c:
        ctx = Ctx(p, State(p.state / "probe.sqlite"), {"iss": c})
        cal = await daily.Calendar.load(ctx)
        st = await daily.start_condition(ctx, cal, daily.today_msk(), False, 0, 0)
        REQ["test"] += ctx.requests
    D = st["D"]
    print(f"  D = {D} (ready={st['ready']})")
    info = await prepare(p, D)
    dbf = p.state / "tasks.sqlite"

    # -- dry run -----------------------------------------------------------------------------------------------------
    h0 = _state_dump(dbf)
    s = await daily.run(str(ROOT), dry=True, wait=False, auto=False, ref_wait_min=0,
                        dump=str(p.root / "dry_changes.csv"))
    REQ["test"] += s["requests"]
    print(daily.format_summary(s))
    check(_state_dump(dbf) == h0, "dry run: the queue and kv are byte-identical")
    check(not (p.lake / "daily_events").exists() and not (p.state / "daily" / "listing").exists(),
          "dry run: no events file, no listing baseline written")
    dry_changes = {(r[0], r[1], r[2]) for r in (tuple(x) for x in
                   __import__("csv").reader((p.root / "dry_changes.csv").open(encoding="utf-8")))}
    check(not s["errors"], f"dry run: no item errors ({s['errors']})")

    # -- real run ----------------------------------------------------------------------------------------------------
    s = await daily.run(str(ROOT), wait=False, auto=False, ref_wait_min=0, dump=str(p.root / "real_changes.csv"))
    REQ["test"] += s["requests"]
    print(daily.format_summary(s))
    check(not s["errors"], f"real run: no item errors ({s['errors']})")
    real_changes = {(r[0], r[1], r[2]) for r in (tuple(x) for x in
                    __import__("csv").reader((p.root / "real_changes.csv").open(encoding="utf-8")))}
    check(dry_changes == real_changes and len(real_changes) > 1,
          f"dry-run report == what the real run did ({len(real_changes) - 1} changes)")
    st_ = State(dbf)
    cur_m = f"{D:%Y-%m}"
    for mk in ("stock/shares", "currency/index", "futures/forts"):
        r = _row(st_, "history", f"{mk}/{cur_m}")
        check(r and r["status"] == "pending" and in_band(r["priority"]) and r["params"]["hi"] == D.isoformat(),
              f"history {mk}/{cur_m}: requeued into the daily band, hi = D")
    prev_m = (D.replace(day=1) - dt.timedelta(days=1))
    lo4 = daily.Calendar().back(D, 4)
    r = _row(st_, "history", f"stock/shares/{prev_m:%Y-%m}")
    want = "pending" if lo4.month != D.month else "done"
    check(r and r["status"] == want, f"history shares previous month: {want} (window starts {lo4})")
    r = _row(st_, "totals", cur_m)
    check(r and r["status"] == "pending" and in_band(r["priority"]), "totals: current month requeued")
    days_new = [k for k in (f"bonds/{(D - dt.timedelta(days=i)).isoformat()}" for i in range(0, 3))]
    got = [_row(st_, "ticks", k) for k in days_new]
    check(all(g and g["status"] == "pending" and in_band(g["priority"]) for g in got),
          f"ticks: missing days of the window added to the daily band ({days_new})")
    r = _row(st_, "ticks", f"bonds/{(D - dt.timedelta(days=3)).isoformat()}")
    check(r and r["status"] == "done", "ticks: done days are final (not requeued)")
    ck_split, ck_sber, ck_none = info["candle_keys"]
    r = _row(st_, "candles", ck_split)
    check(r and r["status"] == "pending" and r["params"].get("full") is True and in_band(r["priority"]),
          f"candles: fetched before the split {info['split']} -> forced, full=true")
    r = _row(st_, "candles", ck_sber)
    check(r and r["status"] == "pending" and in_band(r["priority"]), "candles: traded SBER current year re-run")
    check(_row(st_, "candles", ck_none)["status"] == "done", "candles: not traded -> untouched")
    ev = pq.read_table(p.lake / "daily_events" / f"year={daily.today_msk().year}" /
                       f"{daily.today_msk().isoformat()}.parquet").to_pylist()
    check(any(e["event"] == "split" and e["secid"] == info["split"][0] for e in ev),
          f"events: the new split {info['split']} is reported")
    check((p.state / "daily" / "listing" / "stock__shares.parquet").exists(), "listing diff: baseline saved")
    if info.get("algopack"):
        keys = [f"fx/tradestats/{(D - dt.timedelta(days=i)).isoformat()}" for i in range(0, 3)]
        got = [_row(st_, "algopack", k) for k in keys]
        check(all(g and in_band(g["priority"]) for g in got if g) and any(got), "algopack: window days queued")
        old = _row(st_, "algopack", info["algopack"][-1])
        check(old["status"] == "done", "algopack: days before the window untouched")
    check(st_.kv_get("daily.last", {}).get("D") == D.isoformat(), "kv daily.last = D")
    # -- the lane re-runs the cheapest requeued month (currency/index) -------------------------------------------------
    _set(st_, "history", [f"stock/shares/{cur_m}", f"futures/forts/{cur_m}", f"stock/shares/{prev_m:%Y-%m}",
                          f"futures/forts/{prev_m:%Y-%m}", f"currency/index/{prev_m:%Y-%m}"])
    st_.close()
    await run_lane("iss", 2, 1, ["history"], str(ROOT), max_tasks=1)
    st_ = State(dbf)
    r = _row(st_, "history", f"currency/index/{cur_m}")
    check(r and r["status"] == "done", "lane: currency/index current month re-run")
    f = p.lake / "history" / "engine=currency" / "market=index" / f"year={D.year}" / f"{cur_m}.parquet"
    t = pq.read_table(f)
    dates = sorted(set(t.column("tradedate").to_pylist()))
    check(dates and dates[-1] == D and dates[0] >= D.replace(day=1),
          f"parquet: tradedates {dates[0]}..{dates[-1]} inside the month, up to D")
    async with Client("iss", rate=2) as c:
        for d in (dates[0], D):
            doc = await c.get("/history/engines/currency/markets/index/securities", {"date": d.isoformat(),
                                                                                    "limit": 1})
            REQ["test"] += 1
            tot = cursor(doc, "history")["TOTAL"]
            n = sum(1 for x in t.column("tradedate").to_pylist() if x == d)
            check(n == tot, f"parquet: {d} rows {n} == cursor TOTAL {tot}")
    st_.close()

    # -- second run, same D ---------------------------------------------------------------------------------------------
    s = await daily.run(str(ROOT), wait=False, auto=False, ref_wait_min=0)
    REQ["test"] += s["requests"]
    items = {r["item"]: r for r in s["items"]}
    check(s["same_D"] and items["history_shares"]["status"] == "skipped" and items["totals"]["status"] == "skipped",
          "second run for the same D: window items skipped")
    rq = s["queue_changes"].get("history", {}).get("requeued", 0)
    check(rq == 0, f"second run: no history task requeued again ({rq})")

    # -- snapshots job (dry) ------------------------------------------------------------------------------------------
    s = await daily.run(str(ROOT), job="snapshots", slot="0030", dry=True)
    REQ["test"] += s["requests"]
    qc = s["queue_changes"]
    check(qc.get("fwd_snapshot", {}).get("added", 0) >= 5 and "fwd_cbr" in qc and "fwd_calendar" in qc,
          f"snapshots 0030 (dry): forward-only tasks would be added ({ {k: v['added'] for k, v in qc.items()} })")
    check(qc.get("fwd_snapshot", {}).get("daily_band") == 0, "snapshots keep the forward band (ahead of the daily one)")
    check("fwd_specs" not in qc, "snapshots 0030: no duplicate fwd_specs (fwd_snapshot writes the same files)")
    # -- 19:10 (weekend checkpoint of the running FORTS/options session; snap_session is disabled by _conf) -------------
    s = await daily.run(str(ROOT), job="snapshots", slot="1910", dry=True)
    REQ["test"] += s["requests"]
    weekend = daily.today_msk().isoweekday() in (6, 7)
    items = {r["item"]: r for r in s["items"]}
    if not weekend:
        check(s.get("not_today") == ["snap_checkpoint"] and not items, "snapshots 1910 on a weekday: nothing to do")
    elif token():
        added = [k for k in s["queue_changes"].get("fwd_trades", {}).get("sample", [])]
        check(items.get("snap_checkpoint", {}).get("status") == "ok" and any("/ckpt-" in k for k in added) and
              s["queue_changes"]["fwd_trades"]["daily_band"] == 0,
              f"snapshots 1910 (dry, weekend): checkpoint tasks of forts/options would be added ({added})")
    else:
        check(items.get("snap_checkpoint", {}).get("status") == "skipped", "snapshots 1910 without token: skipped")


# ══ part 3: extra checks (own scratch root, other dates / instruments, edge cases) ════════════════════════════
REVIEW_ROOT = Path(os.environ.get("MOEX_TEST_REVIEW_ROOT",
                                  ROOT.parent.parent / "review-daily" / "root_review")).resolve()
if str(REVIEW_ROOT).lower().startswith("d:\\moex_data"):
    sys.exit("refusing to run the test on the real data root")


def _upd_params(state: State, dataset: str, key: str, **kw) -> None:
    r = state.db.execute("SELECT params FROM tasks WHERE dataset=? AND key=?", (dataset, key)).fetchone()
    p = {**json.loads(r[0]), **kw}
    with state.db:
        state.db.execute("UPDATE tasks SET params=? WHERE dataset=? AND key=?", (json.dumps(p), dataset, key))


def _queue_snapshot(path: Path) -> dict:
    con = sqlite3.connect(path)
    try:
        return {(d, k): (s, json.loads(p), daily.BAND_LO <= pr < daily.BAND_HI) for d, k, s, p, pr in con.execute(
            "SELECT dataset, key, status, params, priority FROM tasks")}
    finally:
        con.close()


def _tree_hash(*dirs: Path) -> str:
    h = hashlib.sha256()
    for d in dirs:
        for f in sorted(x for x in d.rglob("*") if x.is_file() and not x.name.startswith("tasks.sqlite")):
            h.update(f"{f.relative_to(d.parent).as_posix()}|".encode() + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


async def review_offline(tmp: Path) -> None:
    print("== review (offline)")
    p = get_paths(tmp)
    state = State(p.state / "tasks.sqlite")
    cal = daily.Calendar()
    D = dt.date(2026, 9, 25)
    env = daily.Env(p, state, {}, cal, dt.date(2026, 9, 26), D, D, None, False, "daily")
    # -- 1. windows: the 62-day catch-up cap must not cut an item's own longer window ------------------------------
    lo, hi = env.window(next(i for i in daily.ITEMS if i.id == "algopack_recheck"))
    check((hi - lo).days == 90, f"window: monthly algopack_recheck keeps its 90 calendar days ({lo}..{hi})")
    env.last_D = D - dt.timedelta(days=100)
    lo2 = env.window(daily.Item("x", ["t"], back=2))[0]
    lo3 = env.window(daily.Item("y", ["t"], calendar_back=90))[0]
    check(lo2 == D - dt.timedelta(days=daily.MAX_CATCHUP_DAYS) and lo3 == D - dt.timedelta(days=90),
          f"window: catch-up after 100 missed days capped at 62 ({lo2}), a 90-day window kept ({lo3})")
    env.last_D = None
    fakes = [FakeMonth()]
    for f in fakes:
        REGISTRY[f.name] = f
    try:
        # -- 2. atomic requeue: a lane worker claiming between two queue writes must get the fresh params ---------
        fm = fakes[0]
        state.add(await fm.plan(Ctx(p, state, {}), start="2026-07-01", end="2026-09-20"))
        _set(state, "t_month", ["m/2026-07", "m/2026-08", "m/2026-09"])
        real_add, grabbed = state.add, {}

        def racing_add(tasks, replace_pending=False):
            t = state.claim("iss", ["t_month"])
            if t:
                grabbed[t.key] = dict(t.p)
                with state.db:
                    state.db.execute("UPDATE tasks SET status='pending', attempts=0 WHERE dataset=? AND key=?",
                                     (t.dataset, t.key))
            return real_add(tasks, replace_pending)
        state.add = racing_add
        try:
            await daily.run_item(env, daily.Item("win", ["t_month"], back=2, inject="month"), 1)
        finally:
            state.add = real_add
        check(grabbed.get("m/2026-09", {}).get("hi") == "2026-09-25",
              f"atomic requeue: a task claimed right after the requeue already has the fresh params ({grabbed})")
        # -- 3. a pending whole-period re-fetch keeps full=true when a window item bumps it -----------------------
        _upd_params(state, "t_month", "m/2026-09", full=True, hi="2026-09-01")
        with state.db:
            state.db.execute("UPDATE tasks SET priority=1e9 WHERE dataset='t_month' AND key='m/2026-09'")
        await daily.run_item(env, daily.Item("win2", ["t_month"], back=2, inject="month"), 2)
        r = _row(state, "t_month", "m/2026-09")
        check(r["status"] == "pending" and r["params"].get("full") is True and r["params"]["hi"] == "2026-09-25" and
              in_band(r["priority"]), "bump: fresh params, but a pending full=true (QA / split) is kept")
    finally:
        for f in fakes:
            REGISTRY.pop(f.name, None)
    # -- 4. QA: whole-period re-runs, old (check=) and new (check_name=) layouts with different schemas ------------
    hk, ck = "stock/shares/2026-09", "stock/shares/ALL/SBER/1/2026"
    state.add([Task("history", hk, "iss", 1e9, {"engine": "stock", "market": "shares", "year": 2026, "month": 9}),
               Task("candles", ck, "iss", 1e9, {"secid": "SBER", "interval": 1, "year": 2026})])
    _set(state, "history", [hk])
    _set(state, "candles", [ck])
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    new = p.lake / "quality" / "check_name=ticks_vs_history" / "market=stock.shares" / "year=2026" / "2026-09.parquet"
    old = p.lake / "quality" / "check=candles_vs_history" / "market=stock.shares" / "year=2026" / "i1.parquet"
    for f in (new, old):
        f.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist([{"date": dt.date(2026, 9, 3), "secid": None, "boardid": "ALL",
                                          "interval": None, "expected": 5.0, "actual": 6.0, "status": "extra",
                                          "detail": "x", "task_status": None, "requeue_dataset": "history",
                                          "requeue_keys": [hk], "checked_at": now}]), new)
    pq.write_table(pa.Table.from_pylist([{"date": dt.date(2026, 9, 2), "status": "fail", "requeue_dataset": "candles",
                                          "requeue_keys": [ck], "checked_at": now}]), old)
    q = daily.qa_step(env, 3)
    rh, rc = _row(state, "history", hk), _row(state, "candles", ck)
    check(q["requeued"] == {"history": 1, "candles": 1} and all(
        x["status"] == "pending" and x["params"].get("full") is True and in_band(x["priority"]) for x in (rh, rc)),
          f"qa: re-runs fetch the whole period (full=true; tail refresh would skip the flagged day), both layouts "
          f"read ({q['requeued']})")
    # -- 5. candles: parked sweep task bumped, stale `full` dropped, split files re-fetched whole exactly once ------
    OLDT, AFTER = OLD, "2026-09-25T06:00:00+00:00"
    sdate = D - dt.timedelta(days=1)

    def ct(secid, iv, y, prio=2e9, **kw):
        return Task("candles", f"stock/shares/ALL/{secid}/{iv}/{y}", "iss", prio,
                    {"engine": "stock", "market": "shares", "board": None, "secid": secid, "interval": iv, "year": y,
                     **kw})
    tasks = {"A": ct("GAZP", 1, 2026, full=True), "B": ct("LKOH", 60, 2026, prio=9.1e9), "C": ct("VTBR", 60, 2026),
             "S1": ct("MTSS", 60, 2024), "S2": ct("MTSS", 60, 2026, prio=-4.9e8), "S3": ct("MTSS", 24, 2025),
             "S4": ct("MTSS", 24, 2026, full=True, split_full=sdate.isoformat()), "S5": ct("MTSS", 1, 2026)}
    state.add(list(tasks.values()))
    _set(state, "candles", [tasks[k].key for k in ("A", "S1")], updated=OLDT)
    _set(state, "candles", [tasks[k].key for k in ("S3", "S4")], updated=AFTER)
    with state.db:
        state.db.execute("UPDATE tasks SET rows=100 WHERE dataset='candles' AND key IN (?, ?)",
                         (tasks["B"].key, tasks["S2"].key))
        state.db.execute("UPDATE tasks SET status='running' WHERE dataset='candles' AND key=?", (tasks["S5"].key,))
    env.splits = [("MTSS", sdate, "1:10")]
    env.traded_cache[("stock", "shares", D)] = {"GAZP", "LKOH", "VTBR", "SBER"}
    item = daily.Item("candles", ["candles"], mode="candles", back=0, anchor="Y")
    res = (await daily.run_item(env, item, 5))[0]
    g = {k: _row(state, "candles", t.key) for k, t in tasks.items()}
    check(res.get("status") == "ok" and res.get("tail") is True and res.get("budget") is None,
          f"candles: TAIL_REFRESH detected, no budget ({res.get('status')}, {res.get('reason')})")
    check(g["A"]["status"] == "pending" and in_band(g["A"]["priority"]) and "full" not in g["A"]["params"],
          "candles: a done file re-runs as a tail refresh (leftover full=true of a QA re-run dropped)")
    check(g["B"]["status"] == "pending" and in_band(g["B"]["priority"]),
          "candles: a fetched task parked in the maintenance band by the weekly sweep is bumped into the daily band")
    check(g["C"]["priority"] == 2e9, "candles: a never-fetched task is left to the backfill")
    ok_split = all(g[k]["status"] == "pending" and g[k]["params"].get("full") is True and
                   g[k]["params"].get("split_full") == sdate.isoformat() and in_band(g[k]["priority"])
                   for k in ("S1", "S2", "S3"))
    check(ok_split and res.get("forced") == 3,
          "candles: split -> files fetched before it, a pending one and one tail-refreshed after it are all forced "
          f"whole (full=true, split_full) ({res.get('forced')})")
    check(g["S4"]["status"] == "done" and g["S5"]["status"] == "running",
          "candles: a file already re-fetched whole after the split and a running one are left alone")
    _set(state, "candles", [tasks[k].key for k in ("S1", "S2", "S3")], updated="2026-09-25T08:00:00+00:00")
    res2 = (await daily.run_item(env, item, 5))[0]
    check(res2.get("forced") == 0, f"candles: the split is handled once (next run forces nothing: {res2.get('forced')})")
    # -- 6. events file: re-writing the same events keeps one row each ---------------------------------------------
    env.events = [daily._event(env, "split", "stock", "shares", "MTSS", None, "x"),
                  daily._event(env, "expiry", "futures", "forts", "SiZ6", None, "y")]
    f1 = daily.write_events(env)
    f2 = daily.write_events(env)
    check(f1 == f2 and pq.read_table(f1).num_rows == 2, "events: a second write of the same events adds no duplicates")
    state.close()


async def review_live() -> None:
    print(f"== review (live): {REVIEW_ROOT}")
    if REVIEW_ROOT.exists():
        shutil.rmtree(REVIEW_ROOT)
    p = get_paths(REVIEW_ROOT)
    (p.root / "daily_jobs.json").write_text(json.dumps({"disable": [
        "forward_safety", "algopack", "algopack_fo_orderstats", "algopack_catchup", "bars_from_ticks", "verify_ticks",
        "rusfar_attributes"]}), encoding="utf-8")
    D0, Y0 = dt.date(2026, 1, 6), dt.date(2026, 1, 7)          # Jan 7 is a holiday: it belongs to D0
    st = State(p.state / "tasks.sqlite")
    async with Client("iss", rate=2) as c:
        ctx = Ctx(p, st, {"iss": c})
        # other markets than part 2: bonds + index history over the year boundary, fetched on Jan 2 (hi = Jan 2)
        hist = await REGISTRY["history"].plan(ctx, markets=["stock/bonds", "stock/index"], start="2025-11-01",
                                              end="2026-01-02")
        st.add(hist)
        _set(st, "history", [t.key for t in hist])
        tk = await REGISTRY["ticks"].plan(ctx, markets=["shares"], start="2025-12-20", end="2025-12-31")
        st.add(tk)
        _set(st, "ticks", [t.key for t in tk])
        _set(st, "ticks", ["shares/2025-12-30", "shares/2025-12-31"], rows=0)   # a trading day and a holiday, 0 rows
        ck = [Task("candles", f"stock/shares/ALL/SBER/24/{y}", "iss", 2e9,
                   {"engine": "stock", "market": "shares", "board": None, "secid": "SBER", "interval": 24, "year": y})
              for y in (2024, 2025, 2026)]
        st.add(ck)
        _set(st, "candles", [t.key for t in ck])
        st.kv_set("daily.last", {"D": "2025-12-29", "job": "daily"})       # missed nights over the new year
        st.kv_set("daily.splits_seen", [])                                   # every split is new -> events
        REQ["test"] += ctx.requests
    st.close()
    dbf = p.state / "tasks.sqlite"
    # -- dry run: queue, kv and every lake/state file untouched ----------------------------------------------------
    h0, t0 = _state_dump(dbf), _tree_hash(p.lake, p.state)
    s = await daily.run(str(REVIEW_ROOT), date=D0.isoformat(), dry=True, auto=False, ref_wait_min=0,
                        dump=str(p.logs / "dry.csv"))
    REQ["test"] += s["requests"]
    check(_state_dump(dbf) == h0 and _tree_hash(p.lake, p.state) == t0 and not s["errors"],
          f"review dry run: queue, kv and all lake/state files byte-identical ({s['errors']})")
    # -- real run over the year boundary with holidays -------------------------------------------------------------
    s = await daily.run(str(REVIEW_ROOT), date=D0.isoformat(), auto=False, ref_wait_min=0)
    REQ["test"] += s["requests"]
    print(daily.format_summary(s))
    check(not s["errors"] and s["D"] == D0 and s["Y"] == Y0, f"D={s['D']} Y={s['Y']} (holiday Jan 7 belongs to D)")
    st = State(dbf)
    for key in ("stock/bonds/2025-12", "stock/bonds/2026-01", "stock/index/2025-12", "stock/index/2026-01"):
        r = _row(st, "history", key)
        check(r and r["status"] == "pending" and in_band(r["priority"]) and r["params"]["hi"] == D0.isoformat(),
              f"history {key}: window D-2 crosses the year -> requeued, hi = {D0}")
    check(all(_row(st, "history", k)["status"] == "done" for k in ("stock/bonds/2025-11", "stock/index/2025-11")),
          "history: November untouched")
    new_days = [f"shares/2026-01-0{i}" for i in range(1, 8)]
    check(all((_row(st, "ticks", k) or {}).get("status") == "pending" and in_band(_row(st, "ticks", k)["priority"])
              for k in new_days), "ticks: missing calendar days Jan 1..7 (holidays, weekend, D, Y) added")
    r30, r31, r26 = (_row(st, "ticks", f"shares/2025-12-{d}") for d in (30, 31, 26))
    check(r30["status"] == "pending" and in_band(r30["priority"]) and r31["status"] == "done" and
          r26["status"] == "done", "ticks: 0-row trading day retried once, 0-row holiday and done days final")
    c24, c25, c26 = (_row(st, "candles", f"stock/shares/ALL/SBER/24/{y}") for y in (2024, 2025, 2026))
    check(c25["status"] == "pending" and c26["status"] == "pending" and in_band(c25["priority"]) and
          c24["status"] == "done", "candles: catch-up over the year boundary re-runs the 2025 and 2026 files, not 2024")
    ev = pq.read_table(p.lake / "daily_events" / f"year={daily.today_msk().year}" /
                       f"{daily.today_msk().isoformat()}.parquet").to_pylist()
    n_split = sum(e["event"] == "split" for e in ev)
    check(n_split == s["events"]["splits"] and n_split > 0, f"events: every split reported once ({n_split})")
    check(st.kv_get("daily.last", {}).get("D") == D0.isoformat(), "kv daily.last advanced to D")
    st.close()
    # -- idempotent re-run with the same D --------------------------------------------------------------------------
    q1, e1 = _queue_snapshot(dbf), ev
    s2 = await daily.run(str(REVIEW_ROOT), date=D0.isoformat(), auto=False, ref_wait_min=0)
    REQ["test"] += s2["requests"]
    q2 = _queue_snapshot(dbf)
    e2 = pq.read_table(p.lake / "daily_events" / f"year={daily.today_msk().year}" /
                       f"{daily.today_msk().isoformat()}.parquet").to_pylist()
    tot = s2["queue_totals"]
    check(q1 == q2 and not tot.get("added") and not tot.get("requeued") and not s2["errors"],
          f"idempotent: the same D again changes no status / params / band ({tot})")
    check(len(e2) == len(e1), f"idempotent: events file has no duplicates ({len(e1)} -> {len(e2)})")
    # -- pagination boundaries: traded instruments vs the cursor TOTAL -------------------------------------------------
    async with Client("iss", rate=2) as c:
        ctx = Ctx(p, State(p.state / "probe.sqlite"), {"iss": c})
        env = daily.Env(p, ctx.state, {"iss": c}, daily.Calendar(), daily.today_msk(), D0, D0, None, True, "daily")
        for d in (D0, dt.date(2014, 1, 9)):                      # 2014-01-09: first day of FORTS tick history
            got = await daily.traded_secids(env, ctx, "futures", "forts", d)
            doc = await c.get("/history/engines/futures/markets/forts/securities",
                              {"date": d.isoformat(), "numtrades": 1, "limit": 1})
            total = cursor(doc, "history")["TOTAL"]
            check(len(got) == total and total > (100 if d == D0 else 0),
                  f"forts {d}: traded {len(got)} == cursor TOTAL {total} (100-row pages, numtrades=1)")
        idx = await daily.traded_secids(env, ctx, "stock", "index", D0)
        shr = await daily.traded_secids(env, ctx, "stock", "shares", D0)
        check("IMOEX" in idx and "SBER" in shr and len(shr) > 500, f"index {len(idx)} / stock {len(shr)} traded")
        REQ["test"] += ctx.requests + 2
        ctx.state.close()
    # -- a broken quality file must not abort the run --------------------------------------------------------------
    qf = p.lake / "quality" / "check_name=ticks_vs_history" / "market=stock.shares" / "year=2026" / "2026-01.parquet"
    qf.parent.mkdir(parents=True, exist_ok=True)
    qf.write_bytes(b"not a parquet file")
    s3 = await daily.run(str(REVIEW_ROOT), date=D0.isoformat(), auto=False, ref_wait_min=0, only=["qa"])
    REQ["test"] += s3["requests"]
    check(any(e["item"] == "qa" for e in s3["errors"]) and Path(s3["summary_file"]).exists(),
          "qa: an unreadable quality file is reported as an error, the run still finishes and writes its summary")


def main() -> int:
    tmp = ROOT.parent / "offline"
    if tmp.exists():
        shutil.rmtree(tmp)
    asyncio.run(offline(tmp))
    rtmp = REVIEW_ROOT.parent / "offline_review"
    if rtmp.exists():
        shutil.rmtree(rtmp)
    asyncio.run(review_offline(rtmp))
    if "--offline" not in sys.argv:
        asyncio.run(live())
        asyncio.run(review_live())
        print(f"  requests of the whole test (approx.): {REQ['test']}")
    print(f"\n{'PASS' if not FAIL else 'FAIL'}: {len(FAIL)} failed checks")
    for f in FAIL:
        print("  -", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
