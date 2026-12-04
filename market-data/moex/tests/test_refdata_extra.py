"""Extra checks for moexdata/datasets/refdata.py (exit code 0 = pass).

    .venv/Scripts/python.exe moex_data/tests/test_refdata_extra.py [--root <scratch root>] [--offline] [--parts ...]

Different instruments / dates / failure modes than tests/test_refdata.py:
offline (fake ISS client, 0 requests)
  O1  circuit breaker: 3 HTML answers in a row on cards -> IncompleteData, <= 2 error rows, a good retry fetches all
  O2  poison card (answer without `boards`) does not block the rest of its bucket; the retry asks only that card
  O3  emitters: an answer for another emitter_id is skipped, the rest written; unreferenced emitters are kept
  O4  engine snapshot: a market that had boards and now answers HTML -> IncompleteData, snapshot untouched;
      a market never seen before answering HTML -> skipped
  O5  turnovers: an empty /iss/turnovers on a day ref_capitalization knows as trading -> IncompleteData, accepted as
      a source gap on the 3rd attempt; a whole month without any row -> IncompleteData
  O6  re-plan with new params is atomic: the requeued bucket carries refresh=live
  O7  plan without /iss/index: static engine list, no sessions / market_dates
  O8  monthly coverage (second review): an `end` in the future is clamped to yesterday; a month first collected
      from a mid-month `start` is requeued by the full plan and completed; a narrower forced re-run replaces only its
      days and keeps the rest (coverage stays the whole month); a whole month accepted as a source gap keeps the
      collected days
  O9  turnovers: an empty engine-level answer of an engine the exchange row shows as active -> IncompleteData,
      accepted as a gap on attempt 3; a later such gap keeps the engine rows collected before
  O10 a daily refresh=missing re-plan keeps a pending bucket's refresh=live (the weekly refresh is not downgraded)
live (iss.moex.com, 2 req/s, ~110 requests; dates / markets / instruments not used by test_refdata.py)
  L1  New Year holidays 2025-01-01..10: capitalization + turnovers only on trading days (1, 4, 5, 7 Jan absent),
      capitalization days = days with stock trades, UPDATETIME = tradedate, engine TOTALS = exchange rows,
      coverage metadata, 1 capitalization request per calendar day
  L2  first days of history: a `start` before the first day is clamped (capitalization 2011-12-19 = 24.2 trn,
      turnovers only from 2012-01-16); turnovers schema 2012 vs 2025
  L3  market dates / sessions of repo, options, foreignshares, gcc, deposit, ccp, currency index vs ISS_API depths
  L4  engine stock (20 markets): boards = /iss/index, column dictionaries of every market; stock dailytable
      non-working days of 2025-01-01..10 carry no capitalization (L1)
  L5  cards of a foreign share (real secid from the foreignshares listing), USDFIXME, IMOEX2, CNYRUB_TOM and two
      series-only FORTS secids (synthetic ref_futures_series) + their emitters
  L6  idempotent re-runs: changeover, FORTS series, capitalization 2011-12 give identical tables / coverage
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from moexdata.config import paths as get_paths
from moexdata.datasets import REGISTRY, Ctx
from moexdata.datasets.base import IncompleteData, today_msk
from moexdata.datasets.refdata import BREAKER, _bucket, ref_path
from moexdata.http import AccessDenied, Client, TransientError
from moexdata.runner import run_lane
from moexdata.state import State, Task
from moexdata.store import read_meta

DEFAULT_ROOT = (r"<home>\AppData\Local\Temp"
                r"\agent_tests\review-refdata")
FAILS: list[str] = []
D = dt.date.fromisoformat


def check(cond, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def q(sql: str) -> list[tuple]:
    con = duckdb.connect()
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def rp(path, hive: bool = False) -> str:
    return f"read_parquet('{Path(path).as_posix()}', hive_partitioning = {str(hive).lower()}, union_by_name = true)"


def wipe(root: Path) -> None:
    assert "agent_tests" in root.as_posix() and not root.as_posix().lower().startswith("d:"), root
    for sub in ("lake", "state", "raw", "catalog"):
        shutil.rmtree(root / sub, ignore_errors=True)


def write_listing(root: Path, rows: dict[tuple[str, str], list[tuple]]) -> None:
    for (e, m), recs in rows.items():
        f = root / "lake" / "listing" / f"engine={e}" / f"market={m}" / "listing.parquet"
        f.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({
            "secid": [r[0] for r in recs], "boardid": [r[1] for r in recs],
            "history_from": pa.array([r[2] for r in recs], pa.date32()),
            "history_till": pa.array([r[3] for r in recs], pa.date32())}), f)


def tasks(root: Path, dataset: str) -> dict[str, tuple]:
    con = sqlite3.connect(root / "state" / "tasks.sqlite")
    try:
        return {r[0]: r[1:] for r in con.execute(
            "SELECT key, status, rows, requests, error, params FROM tasks WHERE dataset=?", (dataset,))}
    finally:
        con.close()


def blk(cols: list[str], data: list[list]) -> dict:
    return {"columns": cols, "data": data}


class FakeClient:
    """Answers from a function path, params -> doc | Exception; counts requests."""

    def __init__(self, fn):
        self.fn, self.n = fn, 0

    async def get(self, path: str, params: dict | None = None):
        self.n += 1
        r = self.fn(path, params or {})
        if isinstance(r, Exception):
            raise r
        return {**r, "_elapsed": 0.01}


def card(secid: str, boards: bool = True) -> dict:
    d = {"description": blk(["name", "title", "value", "type", "sort_order", "is_hidden", "precision"],
                            [["SECID", "code", secid, "string", 1, 0, None],
                             ["EMITTER_ID", "emitter", "1228", "number", 2, 0, None]])}
    if boards:
        d["boards"] = blk(["secid", "boardid", "market", "engine", "is_traded"], [[secid, "TQBR", "shares", "stock", 1]])
    return d


async def run_task(root: Path, dataset: str, key: str, fn, attempts: int = 1) -> tuple[int, int, str]:
    """Run one queued task in-process with a fake client: (rows or -1, requests, error)."""
    p = get_paths(root)
    st = State(p.state / "tasks.sqlite")
    row = st.db.execute("SELECT params FROM tasks WHERE dataset=? AND key=?", (dataset, key)).fetchone()
    task = Task(dataset, key, "iss", 0, json.loads(row[0]), attempts)
    fc = FakeClient(fn)
    ctx = Ctx(p, st, {"iss": fc})
    try:
        n, err = await REGISTRY[dataset].run(ctx, task), ""
    except Exception as e:     # noqa: BLE001 -- inspected by the test
        n, err = -1, f"{type(e).__name__}: {e}"
    st.close()
    return n, fc.n, err


async def plan(root: Path, dataset: str, client=None, **opts) -> int:
    p = get_paths(root)
    st = State(p.state / "tasks.sqlite")
    own = client is None
    c = client or Client("iss", rate=2)
    try:
        ctx = Ctx(p, st, {"iss": c})
        ts = await REGISTRY[dataset].plan(ctx, **opts)
        st.add(ts)
    finally:
        if own:
            await c.aclose()
        st.close()
    for e in ctx.extra.get("plan_errors", []):
        print("  plan note:", e)
    return len(ts)


def table(path: Path) -> pa.Table:
    return pq.read_table(path).replace_schema_metadata(None)


# ══ offline ═══════════════════════════════════════════════════════════════════════════════════════════════════════
def offline(root: Path) -> None:
    wipe(root)
    lake = root / "lake"
    y = dt.date.today() - dt.timedelta(days=1)
    # five shares in one bucket of 32
    names = [f"TST{i:03d}" for i in range(400)]
    b0 = _bucket("TST000", 32)
    same = [s for s in names if _bucket(s, 32) == b0][:5]
    write_listing(root, {("stock", "shares"): [(s, "TQBR", D("2020-01-01"), y) for s in same]})
    key = f"shares/b{b0:03d}"
    CF = ref_path(get_paths(root), "cards_fetched", "grp=shares", name=f"b{b0:03d}")

    print("[O1 breaker]")
    n = asyncio.run(plan(root, "ref_cards", client=FakeClient(lambda p, q: {})))
    r, req, err = asyncio.run(run_task(root, "ref_cards", key, lambda p, q: AccessDenied(f"{p}: HTML answer")))
    rows = table(CF).num_rows if CF.exists() else 0
    check(n == 1 and r == -1 and "consecutive" in err and req == BREAKER and rows == BREAKER - 1,
          f"{BREAKER} HTML answers in a row -> IncompleteData after {req} requests, {rows} error rows kept ({err[:80]})")
    r, req, err = asyncio.run(run_task(root, "ref_cards", key, lambda p, q: card(p.rsplit("/", 1)[1])))
    t = table(CF)
    check(r == 5 and req == 5 and not err and t.column("error").null_count == 5,
          f"good retry fetches all 5 (error cards re-asked): rows {r}, requests {req}, errors left "
          f"{5 - t.column('error').null_count}")

    print("[O2 poison card]")
    wipe(root)
    write_listing(root, {("stock", "shares"): [(s, "TQBR", D("2020-01-01"), y) for s in same]})
    asyncio.run(plan(root, "ref_cards", client=FakeClient(lambda p, q: {})))
    poison = sorted(same)[1]
    r, req, err = asyncio.run(run_task(root, "ref_cards", key, lambda p, q: card(p.rsplit("/", 1)[1],
                                                                            boards=not p.endswith(poison))))
    got = set(table(CF).column("secid").to_pylist())
    check(r == -1 and "inconsistent" in err and req == 5 and got == set(same) - {poison},
          f"poison card {poison} skipped, the other 4 written, task retried ({err[:70]})")
    r, req, err = asyncio.run(run_task(root, "ref_cards", key, lambda p, q: card(p.rsplit("/", 1)[1])))
    check(r == 5 and req == 1 and not err, f"retry asks only the poison card ({req} request), bucket complete ({r})")

    print("[O3 emitters]")
    wipe(root)
    desc = ref_path(get_paths(root), "cards_description", "grp=shares", name="b999")
    desc.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"secid": ["A", "B", "C"], "name": ["EMITTER_ID"] * 3,
                             "value": ["32", "64", "96"]}), desc)      # ids 32/64/96 -> emitter bucket 0
    asyncio.run(plan(root, "ref_emitters", client=FakeClient(lambda p, q: {})))

    def emitter(p, q, wrong=64):
        i = int(p.rsplit("/", 1)[1])
        return {"emitter": blk(["emitter_id", "title", "inn"], [[i + 1 if i == wrong else i, f"E{i}", "1"]])}
    r, req, err = asyncio.run(run_task(root, "ref_emitters", "b00", emitter))
    EF = ref_path(get_paths(root), "emitters", name="b00")
    ids = sorted(table(EF).column("emitter_id").to_pylist()) if EF.exists() else []
    check(r == -1 and "inconsistent" in err and req == 3 and ids == [32, 96],
          f"answer for another emitter_id skipped, the others written ({ids}, {err[:60]})")
    r, req, err = asyncio.run(run_task(root, "ref_emitters", "b00", lambda p, q: emitter(p, q, wrong=None)))
    pq.write_table(pa.table({"secid": ["A"], "name": ["EMITTER_ID"], "value": ["32"]}), desc)   # 64, 96 unreferenced
    n = asyncio.run(plan(root, "ref_emitters", client=FakeClient(lambda p, q: {})))
    ids = sorted(table(EF).column("emitter_id").to_pylist())
    check(r == 3 and req == 1 and n == 0 and ids == [32, 64, 96],
          f"retry asks only 64 ({req}); unreferenced emitters kept, nothing planned ({ids}, {n} tasks)")

    print("[O4 engine snapshot]")
    wipe(root)

    def engine(fail: set[str], markets=("shares", "bonds")):
        def fn(p, q):
            if p == "/engines/stock":
                return {"engine": blk(["id", "name", "title"], [[1, "stock", "x"]]),
                        "timetable": blk(["week_day", "is_work_day"], [[1, 1]]),
                        "dailytable": blk(["date", "is_work_day"], [["2024-01-01", 0], ["2024-01-02", 1]])}
            if p == "/engines/stock/markets":
                return {"markets": blk(["id", "NAME", "title"], [[i, m, m] for i, m in enumerate(markets)])}
            m = p.rsplit("/", 1)[1]
            if m in fail:
                return AccessDenied(f"{p}: HTML answer")
            return {"boards": blk(["id", "boardid", "title"], [[1, m.upper()[:4], m]]),
                    "boardgroups": blk(["id", "slug"], [[1, m]]),
                    "securities": blk(["id", "name", "type"], [[1, "SECID", "string"]])}
        return fn
    asyncio.run(plan(root, "refdata", client=FakeClient(lambda p, q: {}), items=["engine/stock"]))
    r1, _, e1 = asyncio.run(run_task(root, "refdata", "engine/stock", engine(set())))
    BF = ref_path(get_paths(root), "boards", "engine=stock")
    before = table(BF)
    r2, _, e2 = asyncio.run(run_task(root, "refdata", "engine/stock", engine({"shares"})))
    check(r1 > 0 and r2 == -1 and "previous snapshot" in e2 and table(BF).equals(before),
          f"known market answering HTML -> IncompleteData, snapshot untouched ({e2[:70]})")
    r3, _, e3 = asyncio.run(run_task(root, "refdata", "engine/stock", engine({"ndm"}, ("shares", "bonds", "ndm"))))
    check(r3 > 0 and not e3 and table(BF).equals(before), f"new market answering HTML -> skipped, task done ({e3})")

    print("[O5 turnovers cross-check]")
    capf = get_paths(root).lake / "ref_capitalization" / "year=2024" / "2024-06.parquet"
    capf.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"tradedate": pa.array([D("2024-06-14")], pa.date32()), "capitalization": [1.0]}), capf)
    asyncio.run(plan(root, "ref_turnovers", client=FakeClient(lambda p, q: {}), start="2024-06-13", end="2024-06-14"))
    empty = {"turnovers": blk(["NAME", "ID", "NUMTRADES", "VALTODAY", "UPDATETIME"], [])}
    r, req, err = asyncio.run(run_task(root, "ref_turnovers", "2024-06", lambda p, q: empty))
    check(r == -1 and "ref_capitalization has this trading day" in err and req == 2,
          f"empty turnovers on a capitalization day -> IncompleteData ({err[:80]})")
    r, req, err = asyncio.run(run_task(root, "ref_turnovers", "2024-06", lambda p, q: empty, attempts=3))
    check(r == 0 and not err, f"3rd attempt: accepted as a source gap, nothing written, no crash ({r}, {err})")
    asyncio.run(plan(root, "ref_capitalization", client=FakeClient(lambda p, q: {}), start="2024-05-01",
                     end="2024-05-31"))
    nulls = {"capitalization": blk(["capitalization", "tradedate"], [[None, None]])}
    r, req, err = asyncio.run(run_task(root, "ref_capitalization", "2024-05", lambda p, q: nulls))
    check(r == -1 and "no trading day" in err and req == 31, f"a whole month of null answers -> IncompleteData "
                                                              f"({req} requests, {err[:60]})")
    good = {"capitalization": {**blk(["capitalization", "tradedate"], [[1.0, "2024-05-02"]]),
                               "metadata": {"capitalization": {"type": "double"}, "tradedate": {"type": "date"}}}}
    r, req, err = asyncio.run(run_task(root, "ref_capitalization", "2024-05",
                                       lambda p, q: good if q.get("date") == "2024-05-02" else nulls))
    check(r == 1 and not err, f"a month with one trading day passes the check ({r})")

    print("[O6 atomic re-plan]")
    wipe(root)
    write_listing(root, {("stock", "shares"): [(s, "TQBR", D("2020-01-01"), y) for s in same]})
    asyncio.run(plan(root, "ref_cards", client=FakeClient(lambda p, q: {})))
    asyncio.run(run_task(root, "ref_cards", key, lambda p, q: card(p.rsplit("/", 1)[1])))
    st = State(get_paths(root).state / "tasks.sqlite")
    st.db.execute("UPDATE tasks SET status='done' WHERE dataset='ref_cards'")
    st.close()
    n = asyncio.run(plan(root, "ref_cards", client=FakeClient(lambda p, q: {}), refresh="live", max_age_days=-1))
    status, _, _, _, params = tasks(root, "ref_cards")[key]
    check(n == 1 and status == "pending" and json.loads(params)["refresh"] == "live",
          f"done bucket requeued with the new params in one step ({status}, {json.loads(params)['refresh']})")

    print("[O7 plan without /iss/index]")
    wipe(root)
    n = asyncio.run(plan(root, "refdata", client=FakeClient(lambda p, q: TransientError("iss down"))))
    keys = sorted(tasks(root, "refdata"))
    check(n == 16 and "sessions" not in keys and "market_dates" not in keys and "engine/money" in keys,
          f"/iss/index down: 16 tasks with the static engine list, no sessions/market_dates (their snapshots would "
          f"shrink to a short static market list) ({n})")


def cap_doc(d: dt.date, value: float) -> dict:
    return {"capitalization": {**blk(["capitalization", "tradedate"], [[value, d.isoformat()]]),
                               "metadata": {"capitalization": {"type": "double"}, "tradedate": {"type": "date"}}}}


NULL_CAP = {"capitalization": blk(["capitalization", "tradedate"], [[None, None]])}


def mark_done(root: Path, dataset: str) -> None:
    st = State(get_paths(root).state / "tasks.sqlite")
    st.db.execute("UPDATE tasks SET status='done' WHERE dataset=?", (dataset,))
    st.close()


def offline_monthly(root: Path) -> None:
    """O8/O9: coverage (`from`/`till`), the future-`end` clamp, keep-old-rows on re-runs, engine-level suspects."""
    print("[O8 monthly coverage: future end, mid-month start, narrow re-run, accepted gap]")
    wipe(root)
    lake = root / "lake"
    yday = today_msk() - dt.timedelta(days=1)
    asked: list[str] = []

    def nulls(p, q):
        asked.append(q.get("date"))
        return NULL_CAP
    asyncio.run(plan(root, "ref_capitalization", client=FakeClient(lambda p, q: {}),
                     start=(yday - dt.timedelta(days=2)).isoformat(), end=(yday + dt.timedelta(days=40)).isoformat()))
    ts = tasks(root, "ref_capitalization")
    his = {json.loads(v[4])["hi"] for v in ts.values()}
    for k in ts:
        asyncio.run(run_task(root, "ref_capitalization", k, nulls))
    check(his == {yday.isoformat()} and asked and max(asked) == yday.isoformat(),
          f"end in the future is clamped to yesterday: task hi {his}, last day asked {max(asked) if asked else None}")

    wipe(root)
    holidays = {D("2024-05-01"), D("2024-05-09"), D("2024-05-10")}
    trading = [d for d in (D("2024-05-01") + dt.timedelta(days=i) for i in range(31))
               if d.weekday() < 5 and d not in holidays]

    def may(p, q):
        d = D(q["date"])
        return cap_doc(d, float(d.day)) if d in trading else NULL_CAP
    F = lake / "ref_capitalization" / "year=2024" / "2024-05.parquet"
    asyncio.run(plan(root, "ref_capitalization", client=FakeClient(lambda p, q: {}), start="2024-05-15",
                     end="2024-05-31"))
    r1, req1, _ = asyncio.run(run_task(root, "ref_capitalization", "2024-05", may))
    m1 = read_meta(F)
    mark_done(root, "ref_capitalization")
    asyncio.run(plan(root, "ref_capitalization", client=FakeClient(lambda p, q: {}), start="2024-05-01",
                     end="2024-05-31"))
    st1, _, _, _, par1 = tasks(root, "ref_capitalization")["2024-05"]
    r2, req2, _ = asyncio.run(run_task(root, "ref_capitalization", "2024-05", may))
    m2 = read_meta(F)
    got2 = sorted(table(F).column("tradedate").to_pylist())
    check(req1 == 17 and (m1["from"], m1["till"]) == ("2024-05-15", "2024-05-31") and st1 == "pending"
          and json.loads(par1)["lo"] == "2024-05-01" and req2 == 31 and got2 == trading
          and (m2["from"], m2["till"]) == ("2024-05-01", "2024-05-31"),
          f"a month first collected from mid-month (from {m1['from']}) is requeued by the full plan ({st1}) and "
          f"completed: {len(got2)} trading days, from {m2['from']}")

    mark_done(root, "ref_capitalization")
    asyncio.run(plan(root, "ref_capitalization", client=FakeClient(lambda p, q: {}), start="2024-05-01",
                     end="2024-05-31"))
    st2 = tasks(root, "ref_capitalization")["2024-05"][0]
    asyncio.run(plan(root, "ref_capitalization", client=FakeClient(lambda p, q: {}), start="2024-05-20",
                     end="2024-05-22", recent=1))
    r3, req3, _ = asyncio.run(run_task(root, "ref_capitalization", "2024-05",
                                       lambda p, q: cap_doc(D(q["date"]), 999.0)))
    m3 = read_meta(F)
    t3 = {d: v for d, v in zip(table(F).column("tradedate").to_pylist(), table(F).column("capitalization").to_pylist())}
    check(st2 == "done" and req3 == 3 and sorted(t3) == trading and t3[D("2024-05-21")] == 999.0
          and t3[D("2024-05-02")] == 2.0 and m3["kept"] == len(trading) - 3
          and (m3["from"], m3["till"]) == ("2024-05-01", "2024-05-31"),
          f"covered month stays done ({st2}); a narrower forced re-run (3 days) replaces those days and keeps the "
          f"other {m3['kept']}, coverage stays {m3['from']}..{m3['till']}")

    asyncio.run(plan(root, "ref_capitalization", client=FakeClient(lambda p, q: {}), start="2024-05-01",
                     end="2024-05-31", recent=1))
    r4, req4, e4 = asyncio.run(run_task(root, "ref_capitalization", "2024-05", lambda p, q: NULL_CAP, attempts=3))
    m4 = read_meta(F)
    check(not e4 and r4 == len(trading) and sorted(table(F).column("tradedate").to_pylist()) == trading
          and m4["gaps"] and "no trading day" in m4["gaps"][0],
          f"a whole month accepted as a source gap on attempt 3 does not delete the collected days ({r4} rows kept, "
          f"gaps {m4['gaps'][:1]})")

    print("[O9 turnovers: empty engine-level answer of an active engine]")
    wipe(root)
    capf = lake / "ref_capitalization" / "year=2024" / "2024-06.parquet"
    capf.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"tradedate": pa.array([D("2024-06-14")], pa.date32()), "capitalization": [1.0]}), capf)
    cols = ["NAME", "ID", "NUMTRADES", "VALTODAY", "UPDATETIME"]
    ex = {"turnovers": blk(cols, [["stock", 1, 100, 5.0, "2024-06-14 23:50:00"],
                                  ["TOTALS", None, 100, 5.0, "2024-06-14 23:50:00"]])}
    eng = {"turnovers": blk(cols, [["shares", 1, 100, 5.0, "2024-06-14 23:49:58"],
                                   ["TOTALS", None, 100, 5.0, "2024-06-14 23:49:58"]])}
    empty = {"turnovers": blk(cols, [])}

    def tv(engine_doc):
        return lambda p, q: ex if p == "/turnovers" else engine_doc
    asyncio.run(plan(root, "ref_turnovers", client=FakeClient(lambda p, q: {}), start="2024-06-14", end="2024-06-14"))
    T = lake / "ref_turnovers" / "year=2024" / "2024-06.parquet"
    r1, req1, e1 = asyncio.run(run_task(root, "ref_turnovers", "2024-06", tv(empty)))
    written1 = T.exists()
    r2, _, e2 = asyncio.run(run_task(root, "ref_turnovers", "2024-06", tv(empty), attempts=3))
    m2 = read_meta(T)
    check(r1 == -1 and "IncompleteData" in e1 and "engine stock" in e1 and req1 == 2 and not written1
          and r2 == 2 and not e2 and m2["gaps"] and "/engines/stock/turnovers" in m2["gaps"][0],
          f"empty engine-level answer of an active engine -> IncompleteData ({e1[:70]}); accepted as a gap on "
          f"attempt 3 with the exchange rows ({r2} rows, gaps {len(m2['gaps'])})")
    r3, _, e3 = asyncio.run(run_task(root, "ref_turnovers", "2024-06", tv(eng)))
    r4, _, e4 = asyncio.run(run_task(root, "ref_turnovers", "2024-06", tv(empty), attempts=3))
    lv = sorted(q(f"SELECT level, name FROM {rp(T)}"))
    check(r3 == 4 and not e3 and r4 == 4 and not e4 and read_meta(T)["kept"] == 2
          and lv == [("engine", "TOTALS"), ("engine", "shares"), ("exchange", "TOTALS"), ("exchange", "stock")],
          f"a later empty engine-level answer (accepted gap) keeps the engine rows collected before ({lv})")


def offline_replan(root: Path) -> None:
    """O10: a daily refresh=missing plan does not downgrade a pending weekly refresh=live bucket."""
    print("[O10 re-plan keeps a pending task's stronger refresh]")
    wipe(root)
    y = dt.date.today() - dt.timedelta(days=1)
    names = [f"TST{i:03d}" for i in range(400)]
    b0 = _bucket("TST000", 32)
    same = [s for s in names if _bucket(s, 32) == b0][:6]
    key = f"shares/b{b0:03d}"
    write_listing(root, {("stock", "shares"): [(s, "TQBR", D("2020-01-01"), y) for s in same[:5]]})
    asyncio.run(plan(root, "ref_cards", client=FakeClient(lambda p, q: {})))
    asyncio.run(run_task(root, "ref_cards", key, lambda p, q: card(p.rsplit("/", 1)[1])))
    mark_done(root, "ref_cards")
    asyncio.run(plan(root, "ref_cards", client=FakeClient(lambda p, q: {}), refresh="live", max_age_days=-1))
    write_listing(root, {("stock", "shares"): [(s, "TQBR", D("2020-01-01"), y) for s in same]})   # + one new secid
    n = asyncio.run(plan(root, "ref_cards", client=FakeClient(lambda p, q: {})))                 # daily: missing
    status, _, _, _, params = tasks(root, "ref_cards")[key]
    r, req, err = asyncio.run(run_task(root, "ref_cards", key, lambda p, q: card(p.rsplit("/", 1)[1])))
    check(n == 1 and status == "pending" and json.loads(params)["refresh"] == "live" and req == 6 and r == 6
          and not err, f"pending live bucket keeps refresh=live after a daily missing plan ({json.loads(params)}); "
                       f"the run re-asks the 5 stale cards and the new one ({req} requests)")


# ══ live ══════════════════════════════════════════════════════════════════════════════════════════════════════════
def live(root: Path, parts: set[str]) -> None:
    wipe(root)
    lake = root / "lake"

    async def run(ds: list[str]):
        # the lane exits early (graceful reload) when any moexdata source file changes on disk (the package may be
        # edited while the test runs): re-enter while claimable tasks of these datasets remain
        for _ in range(5):
            await run_lane("iss", rate=2, workers=2, datasets=ds, root=str(root))
            con = sqlite3.connect(root / "state" / "tasks.sqlite")
            left = con.execute(f"SELECT count(*) FROM tasks WHERE status='pending' AND (not_before IS NULL OR "
                               f"not_before <= ?) AND dataset IN ({','.join('?' * len(ds))})",
                               [dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), *ds]).fetchone()[0]
            con.close()
            if not left:
                break

    def all_done(ds: str) -> None:
        ts = tasks(root, ds)
        bad = {k: (v[0], (v[3] or "")[:160]) for k, v in ts.items() if v[0] != "done"}
        check(ts and not bad, f"{ds}: {len(ts)} tasks done, {sum(v[2] or 0 for v in ts.values())} requests"
              + (f" -- not done {bad}" if bad else ""))

    for part, fn in (("L1", l1_holidays), ("L2", l2_first_days), ("L3", l3_markets), ("L4", l4_stock_engine),
                     ("L5", l5_cards), ("L6", l6_idempotent)):
        if part in parts:
            fn(root, lake, run, all_done)
    con = sqlite3.connect(root / "state" / "tasks.sqlite")
    print("requests by dataset (last run of each task):",
          con.execute("SELECT dataset, sum(requests) FROM tasks GROUP BY 1").fetchall())
    con.close()


def l1_holidays(root, lake, run, all_done) -> None:
    print("[L1 New Year holidays 2025-01-01..10: capitalization + turnovers]")
    asyncio.run(plan(root, "ref_capitalization", start="2025-01-01", end="2025-01-10"))
    asyncio.run(plan(root, "ref_turnovers", start="2025-01-01", end="2025-01-10"))
    asyncio.run(run(["ref_capitalization", "ref_turnovers"]))
    all_done("ref_capitalization")
    all_done("ref_turnovers")
    CAP = lake / "ref_capitalization" / "year=2025" / "2025-01.parquet"
    TO = lake / "ref_turnovers" / "year=2025" / "2025-01.parquet"
    cap = dict(q(f"SELECT tradedate, capitalization FROM {rp(CAP)}"))
    stock = {r[0] for r in q(f"SELECT tradedate FROM {rp(TO)} WHERE level = 'exchange' AND name = 'stock' "
                             f"AND numtrades > 0")}
    days = {r[0] for r in q(f"SELECT DISTINCT tradedate FROM {rp(TO)}")}
    closed = {D("2025-01-01"), D("2025-01-04"), D("2025-01-05"), D("2025-01-07")}
    check(len(cap) >= 3 and not (set(cap) | days) & closed and set(cap) == stock
          and all(D("2025-01-01") <= x <= D("2025-01-10") for x in days) and all(v > 1e13 for v in cap.values()),
          f"holidays and weekends absent (1, 4, 5, 7 Jan); capitalization days = days with stock trades "
          f"{sorted(cap)}; turnovers days {sorted(days)}")
    bad = q(f"SELECT tradedate, level, engine, name, updatetime FROM {rp(TO)} "
            f"WHERE numtrades > 0 AND CAST(updatetime AS DATE) <> tradedate")
    (dups,), = q(f"SELECT count(*) - count(DISTINCT (tradedate, level, coalesce(engine, ''), name)) FROM {rp(TO)}")
    mism = q(f"""SELECT x.tradedate, x.name, x.numtrades, e.numtrades FROM {rp(TO)} x JOIN {rp(TO)} e
                 ON e.level = 'engine' AND e.engine = x.name AND e.name = 'TOTALS' AND e.tradedate = x.tradedate
                 WHERE x.level = 'exchange' AND x.numtrades IS DISTINCT FROM e.numtrades""")
    (eng_days,), = q(f"SELECT count(DISTINCT tradedate) FROM {rp(TO)} WHERE level = 'engine' AND engine = 'stock'")
    check(not bad and dups == 0 and not mism and eng_days == len(stock),
          f"UPDATETIME of every active row is its tradedate ({bad[:2]}); key unique ({dups}); engine TOTALS = "
          f"exchange rows ({mism[:2]}); stock market breakdown on all {eng_days} stock days")
    mc, mt = read_meta(CAP), read_meta(TO)
    req = tasks(root, "ref_capitalization")["2025-01"][2]
    check((mc["from"], mc["till"], mt["from"], mt["till"]) == ("2025-01-01", "2025-01-10", "2025-01-01", "2025-01-10")
          and not mc["gaps"] and not mt["gaps"] and req == 10,
          f"coverage metadata from/till 2025-01-01..10 on both files, no gaps, capitalization 1 request per calendar "
          f"day ({req})")


def l2_first_days(root, lake, run, all_done) -> None:
    print("[L2 first days of history: start before the first day is clamped]")
    asyncio.run(plan(root, "ref_capitalization", start="2011-12-01", end="2011-12-20"))
    asyncio.run(plan(root, "ref_turnovers", start="2012-01-01", end="2012-01-16"))
    tc, tt = tasks(root, "ref_capitalization"), tasks(root, "ref_turnovers")
    check(json.loads(tc["2011-12"][4])["lo"] == "2011-12-19" and "2011-12" not in tt
          and json.loads(tt["2012-01"][4])["lo"] == "2012-01-16",
          "capitalization clamped to 2011-12-19, turnovers to 2012-01-16 (no 2011 turnovers task)")
    asyncio.run(run(["ref_capitalization", "ref_turnovers"]))
    all_done("ref_capitalization")
    all_done("ref_turnovers")
    C11 = lake / "ref_capitalization" / "year=2011" / "2011-12.parquet"
    T12 = lake / "ref_turnovers" / "year=2012" / "2012-01.parquet"
    cap = q(f"SELECT tradedate, capitalization FROM {rp(C11)} ORDER BY 1")
    check([r[0] for r in cap] == [D("2011-12-19"), D("2011-12-20")] and abs(cap[0][1] - 24196941333431.47) < 1e3
          and read_meta(C11)["from"] == "2011-12-19" and tasks(root, "ref_capitalization")["2011-12"][2] == 2,
          f"capitalization: first day 2011-12-19 = 24.2 trn, 2 requests ({cap})")
    to = q(f"SELECT DISTINCT tradedate FROM {rp(T12)}")
    st = q(f"""SELECT x.numtrades, e.numtrades FROM {rp(T12)} x JOIN {rp(T12)} e ON e.level = 'engine'
               AND e.engine = 'stock' AND e.name = 'TOTALS' WHERE x.level = 'exchange' AND x.name = 'stock'""")
    check(to == [(D("2012-01-16"),)] and st and st[0][0] == st[0][1] and st[0][0] > 100000
          and (read_meta(T12)["from"], read_meta(T12)["till"]) == ("2012-01-16", "2012-01-16"),
          f"turnovers: only 2012-01-16, stock {st} trades = engine TOTALS")
    T25 = lake / "ref_turnovers" / "year=2025" / "2025-01.parquet"
    if T25.exists():
        s12, s25 = pq.read_schema(T12), pq.read_schema(T25)
        common = set(s12.names) & set(s25.names)
        diff = {c: (str(s12.field(c).type), str(s25.field(c).type)) for c in common
                if s12.field(c).type != s25.field(c).type}
        check(not diff and {"tradedate", "level", "engine", "name", "numtrades", "valtoday", "updatetime"} <= common,
              f"turnovers schema 2012 vs 2025: same types ({diff}); columns in one year only "
              f"{sorted(set(s12.names) ^ set(s25.names))}")


def l3_markets(root, lake, run, all_done) -> None:
    print("[L3 market dates and sessions of repo / options / foreignshares / gcc / deposit / ccp / currency index]")
    mk = ["stock/repo", "futures/options", "stock/foreignshares", "stock/gcc", "stock/deposit", "stock/ccp",
          "currency/index"]
    asyncio.run(plan(root, "refdata", items=["market_dates", "sessions"], markets=mk))
    asyncio.run(run(["refdata"]))
    all_done("refdata")
    md = {f"{e}/{m}": (a, b) for e, m, a, b in q(f"SELECT engine, market, \"from\", till "
                                                 f"FROM {rp(lake / 'ref_market_dates/market_dates.parquet')}")}
    want = {"stock/repo": D("2002-03-27"), "futures/options": D("2001-09-19"), "stock/foreignshares": D("2020-08-24"),
            "stock/gcc": D("2016-02-29"), "stock/deposit": D("2017-07-24"), "stock/ccp": D("2013-02-05")}
    got = {k: md.get(k, (None,))[0] for k in want}
    check(got == want and md.get("stock/foreignshares", (None, None))[1] == D("2024-03-29")
          and all(a <= b for a, b in md.values()) and set(md) <= set(mk),
          f"history depths as in ISS_API §7/§8.8 ({ {k: str(v) for k, v in got.items()} }), foreignshares till "
          f"2024-03-29, only the requested markets ({sorted(md)})")
    ses = dict(q(f"SELECT engine || '/' || market, list(id ORDER BY id) "
                 f"FROM {rp(lake / 'ref_sessions/sessions.parquet')} GROUP BY 1"))
    check(ses and set(ses) <= set(mk) and all(3 in v for v in ses.values()),
          f"sessions of the stock markets among them, each with the day total 3: {ses}")


def l4_stock_engine(root, lake, run, all_done) -> None:
    print("[L4 engine stock (20 markets): boards = /iss/index, column dictionaries, calendar]")
    asyncio.run(plan(root, "refdata", items=["index", "engine/stock"]))
    asyncio.run(run(["refdata"]))
    all_done("refdata")
    IB, IM = rp(lake / "ref_index_boards/index_boards.parquet"), rp(lake / "ref_index_markets/index_markets.parquet")
    want = set(q(f"SELECT m.market_name, b.boardid FROM {IB} b JOIN {IM} m ON m.market_id = b.market_id "
                 f"AND m.trade_engine_id = b.engine_id WHERE m.trade_engine_name = 'stock'"))
    BF = lake / "ref_boards" / "engine=stock" / "boards.parquet"
    have = set(q(f"SELECT market, boardid FROM {rp(BF)}"))
    cols = {m for (m,) in q(f"SELECT DISTINCT market FROM {rp(lake / 'ref_columns/engine=stock/columns.parquet')}")}
    (dup,), = q(f"SELECT count(*) - count(DISTINCT (market, boardid)) FROM {rp(BF)}")
    check(have == want and len(want) > 300 and ("shares", "TQBR") in have and {m for m, _ in want} <= cols
          and dup == 0, f"stock boards {len(have)} = /iss/index {len(want)} (diff {sorted(have ^ want)[:4]}), "
                        f"column dictionaries for all {len(cols)} markets, (market, boardid) unique")
    DT = rp(lake / "ref_dailytable/engine=stock/dailytable.parquet")
    (dmin, dn, du), = q(f"SELECT min(date), count(*), count(DISTINCT date) FROM {DT}")
    off = {r[0] for r in q(f"SELECT date FROM {DT} WHERE is_work_day = 0 "
                           f"AND date BETWEEN DATE '2025-01-01' AND DATE '2025-01-10'")}
    CAP = lake / "ref_capitalization" / "year=2025" / "2025-01.parquet"
    capd = {r[0] for r in q(f"SELECT tradedate FROM {rp(CAP)}")} if CAP.exists() else set()
    check(dmin == D("2018-05-09") and dn == du and dn >= 60 and not (off & capd),
          f"stock dailytable from 2018-05-09, {dn} unique dates; its non-working days of 2025-01-01..10 "
          f"{sorted(off)} carry no capitalization ({sorted(off & capd)})")


def l5_cards(root, lake, run, all_done) -> None:
    print("[L5 cards: foreign share, currency fixing, index, CNY, FORTS series-only secids + emitters]")
    y = today_msk() - dt.timedelta(days=1)

    async def one_foreign() -> tuple:
        async with Client("iss", rate=2) as c:
            d = await c.get("/history/engines/stock/markets/foreignshares/listing", {"limit": 1000, "start": 0})
        rs = [r for r in _lrows(d, "securities") if r.get("secid") and r.get("history_till")]
        r = max(rs, key=lambda r: (r["history_till"], r["secid"]))
        return r["secid"], r["boardid"], D(r["history_from"]), D(r["history_till"])
    fs = asyncio.run(one_foreign())
    write_listing(root, {("stock", "foreignshares"): [fs],
                         ("currency", "index"): [("USDFIXME", "FIXI", D("2019-08-01"), y)],
                         ("stock", "index"): [("IMOEX2", "SNDX", D("2020-06-22"), y)],
                         ("currency", "selt"): [("CNYRUB_TOM", "CETS", D("2017-10-30"), y)]})
    FS = lake / "ref_futures_series" / "futures_series.parquet"      # synthetic 2-row series: series-only secids
    FS.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"secid": ["SiZ8", "RIZ8"], "name": ["Si-12.18", "RTS-12.18"],
                             "expiration_date": pa.array([D("2018-12-20"), D("2018-12-20")], pa.date32()),
                             "is_traded": pa.array([0, 0], pa.int64())}), FS)
    n = asyncio.run(plan(root, "ref_cards"))
    asyncio.run(run(["ref_cards"]))
    all_done("ref_cards")
    CF = rp(lake / "ref_cards_fetched/*/*.parquet", True)
    CBD = rp(lake / "ref_cards_boards/*/*.parquet", True)
    got = {s: (g, nd, e) for s, g, nd, e in q(f"SELECT secid, grp, n_description, error FROM {CF}")}
    want = {fs[0]: "shares", "USDFIXME": "index", "IMOEX2": "index", "CNYRUB_TOM": "selt", "SiZ8": "forts",
            "RIZ8": "forts"}
    listed = [fs[0], "USDFIXME", "IMOEX2", "CNYRUB_TOM"]
    check({s: v[0] for s, v in got.items()} == want and all(v[2] is None for v in got.values())
          and all(got[s][1] > 5 for s in listed) and tasks(root, "ref_cards") and n == len(tasks(root, "ref_cards")),
          f"{n} buckets; groups by listing market (+2 series-only secids as forts), listed cards non-empty, "
          f"no errors: {got}")
    eng = dict(q(f"SELECT req_secid, list(DISTINCT engine || '/' || market) FROM {CBD} GROUP BY 1"))
    exp = {fs[0]: "stock/foreignshares", "USDFIXME": "currency/index", "IMOEX2": "stock/index",
           "CNYRUB_TOM": "currency/selt"}
    ser = {s: eng.get(s) for s in ("SiZ8", "RIZ8")}
    check(all(m in eng.get(s, []) for s, m in exp.items())
          and all(v is None or all(x.startswith("futures/") for x in v) for v in ser.values()),
          f"boards on the listing markets ({ {s: eng.get(s, [])[:2] for s in exp} }); series-only cards on futures "
          f"boards or empty ({ser})")
    bad = q(f"SELECT secid, value FROM {rp(lake / 'ref_cards_description/*/*.parquet', True)} "
            f"WHERE name = 'SECID' AND upper(value) <> upper(secid)")
    (dup,), = q(f"SELECT count(*) - count(DISTINCT (req_secid, boardid)) FROM {CBD}")
    check(not bad and dup == 0, f"card SECID = requested ({bad}); boards key unique ({dup})")
    asyncio.run(plan(root, "ref_emitters"))
    if tasks(root, "ref_emitters"):
        asyncio.run(run(["ref_emitters"]))
        all_done("ref_emitters")
        em = q(f"SELECT emitter_id, found, title, error FROM {rp(lake / 'ref_emitters/*.parquet')}")
        check(em and all(r[1] and r[2] and r[3] is None for r in em),
              f"{len(em)} emitters of these cards found with a title ({[(r[0], (r[2] or '')[:30]) for r in em]})")


def l6_idempotent(root, lake, run, all_done) -> None:
    print("[L6 idempotent re-runs: changeover, FORTS series, capitalization 2011-12]")
    asyncio.run(plan(root, "refdata", items=["changeover", "series/forts"]))
    asyncio.run(run(["refdata"]))
    CO, FS = lake / "ref_changeover" / "changeover.parquet", lake / "ref_futures_series" / "futures_series.parquet"
    before = [table(CO), table(FS)]
    asyncio.run(plan(root, "refdata", items=["changeover", "series/forts"]))
    asyncio.run(run(["refdata"]))
    after = [table(CO), table(FS)]
    check(all(a.equals(b) for a, b in zip(before, after)) and after[1].num_rows >= 11120,
          f"re-run of changeover / FORTS series: identical tables ({[t.num_rows for t in after]} rows)")
    C11 = lake / "ref_capitalization" / "year=2011" / "2011-12.parquet"
    if C11.exists():
        b, mb = table(C11), read_meta(C11)
        asyncio.run(plan(root, "ref_capitalization", start="2011-12-01", end="2011-12-20", recent=1))
        asyncio.run(run(["ref_capitalization"]))
        ma = read_meta(C11)
        check(table(C11).equals(b) and (ma["from"], ma["till"], ma["kept"]) == (mb["from"], mb["till"], 0),
              f"capitalization 2011-12 re-run: identical table and coverage ({b.num_rows} rows, "
              f"{ma['from']}..{ma['till']})")


def _lrows(doc: dict, block: str) -> list[dict]:
    b = doc.get(block) or {}
    return [dict(zip([c.lower() for c in b.get("columns", [])], r)) for r in b.get("data", [])]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--offline", action="store_true", help="only the fake-client checks (no requests)")
    ap.add_argument("--parts", default="O,L1,L2,L3,L4,L5,L6",
                    help="subset of O (offline), L1..L6 (live; L2 compares schemas with L1, L4 checks L1's calendar)")
    a = ap.parse_args()
    root = Path(a.root)
    parts = set(a.parts.split(","))
    if "O" in parts:
        offline(root)
        offline_monthly(root)
        offline_replan(root)
    if not a.offline and parts - {"O"}:
        live(root, parts)
    print("FAILED:" if FAILS else "PASSED", *FAILS, sep="\n  ")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
