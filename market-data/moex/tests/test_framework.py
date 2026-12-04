#!/usr/bin/env python3
"""Framework checks (live, small): tail refresh of history/candles gives the same data as a full fetch with far
fewer requests; State.requeue by keys/since, requeue_with, release; cli list parsing; blocks typing.

Offline tests: blocks conversion with invalid data, state helpers.

    python moex_data/tests/test_framework.py [--root <scratch root>]
"""
from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
import tempfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from moexdata.blocks import block_table
from moexdata.cli import _opts
from moexdata.config import paths
from moexdata.datasets import REGISTRY, Ctx
from moexdata.http import Client
from moexdata.state import State, Task

FAIL = []


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not ok else ""))
    if not ok:
        FAIL.append(name)


def run_offline_tests():
    """Offline block conversion tests: invalid data tracking, fractional values in int columns."""
    # Test 1: Fractional values in int columns should become null, not truncate
    doc = {"test": {"columns": ["id", "count"], "data": [[1, 10], [2, 20.5], [3, 30]], "metadata": {"id": {"type": "int64"}, "count": {"type": "int64"}}}}
    t = block_table(doc, "test")
    check("int column: fractional value nulled", t.column("count")[1].as_py() is None, f"got {t.column('count')[1].as_py()}")
    check("int column: whole numbers preserved", t.column("count")[0].as_py() == 10 and t.column("count")[2].as_py() == 30)

    # Test 2: Invalid dates should become null
    doc = {"test": {"columns": ["d"], "data": [["2026-01-15"], ["0000-00-00"], ["invalid"], [None]], "metadata": {"d": {"type": "date"}}}}
    t = block_table(doc, "test")
    check("date: valid date preserved", t.column("d")[0].as_py() is not None)
    check("date: zero date nulled", t.column("d")[1].as_py() is None)
    check("date: invalid date nulled", t.column("d")[2].as_py() is None)
    check("date: null preserved", t.column("d")[3].as_py() is None)

    # Test 3: Empty/bad strings in numeric columns (using ISS type name "double" not "float64")
    doc = {"test": {"columns": ["x"], "data": [["10"], [""], ["abc"], ["20.5"]], "metadata": {"x": {"type": "double"}}}}
    t = block_table(doc, "test")
    check("float: valid values parsed", t.column("x")[0].as_py() == 10.0 and t.column("x")[3].as_py() == 20.5)
    check("float: empty string nulled", t.column("x")[1].as_py() is None)
    check("float: invalid string nulled", t.column("x")[2].as_py() is None)


async def run_task(ctx, t):
    ctx.requests = 0
    rows = await REGISTRY[t.dataset].run(ctx, t)
    return rows, ctx.requests


async def main(root: Path):
    # Offline tests (no network required)
    run_offline_tests()

    p = paths(root)
    st = State(p.state / "tasks.sqlite")
    c = Client("iss", rate=2)
    ctx = Ctx(p, st, {"iss": c})

    # history: full month then tail
    t = Task("history", "stock/index/2026-08", "iss", 0, {"engine": "stock", "market": "index", "year": 2026,
                                                        "month": 8, "lo": "1995-09-01", "hi": "2026-09-26",
                                                        "extra": {}})
    rows_full, req_full = await run_task(ctx, t)
    f = p.lake / "history" / "engine=stock" / "market=index" / "year=2026" / "2026-08.parquet"
    a = pq.read_table(f, partitioning=None)
    rows_tail, req_tail = await run_task(ctx, t)
    b = pq.read_table(f, partitioning=None)
    check("history tail: same rows", rows_full == rows_tail == a.num_rows == b.num_rows, f"{rows_full} {rows_tail}")
    check("history tail: fewer requests", req_tail < req_full, f"{req_tail} vs {req_full}")
    check("history tail: no partition columns in file", "engine" not in b.column_names and "year" not in b.column_names)
    key = ["secid", "tradedate", "boardid"]
    check("history tail: identical content", a.sort_by([(k, "ascending") for k in key]).equals(
        b.sort_by([(k, "ascending") for k in key])))
    t_full = Task(t.dataset, t.key, t.lane, 0, {**t.p, "full": True})
    rows_f2, req_f2 = await run_task(ctx, t_full)
    check("history full=true re-fetches all", req_f2 >= req_full and rows_f2 == rows_full, f"{req_f2} {rows_f2}")

    # candles: full year then tail
    tc = Task("candles", "stock/shares/ALL/SBER/60/2026", "iss", 0, {"engine": "stock", "market": "shares",
                                                                   "board": None, "secid": "SBER", "interval": 60,
                                                                   "year": 2026})
    r1, q1 = await run_task(ctx, tc)
    cf = p.lake / "candles" / "interval=60" / "engine=stock" / "market=shares" / "board=ALL" / "secid=SBER" / "2026.parquet"
    ca = pq.read_table(cf, partitioning=None)
    r2, q2 = await run_task(ctx, tc)
    cb = pq.read_table(cf, partitioning=None)
    # the bar still forming during a live session may come and go between two requests: compare closed bars
    import datetime as dt
    import pyarrow as pa
    import pyarrow.compute as pc
    cutoff = pa.scalar(dt.datetime.now() - dt.timedelta(days=1), pa.timestamp("ms"))
    ca_c = ca.filter(pc.less(ca.column("begin"), cutoff)).sort_by("begin")
    cb_c = cb.filter(pc.less(cb.column("begin"), cutoff)).sort_by("begin")
    check("candles tail: same closed bars", ca_c.num_rows == cb_c.num_rows and abs(r1 - r2) <= 1, f"{r1} {r2}")
    check("candles tail: fewer requests", q2 < q1, f"{q2} vs {q1}")
    check("candles tail: identical content of closed bars", ca_c.equals(cb_c))
    check("candles tail: no partition columns", "secid" not in cb.column_names)

    # state helpers
    st.add([Task("x", f"k/2026-09-{d:02d}", "iss", d, {}) for d in range(1, 31)])
    for d in range(1, 31):
        tt = st.claim("iss", ["x"])
        st.done(tt, 1, 1, note="n" if d == 3 else None)
    n = st.requeue("x", since="k/2026-09-20")
    check("requeue since", n == 11, str(n))
    n = st.requeue("x", keys=[f"k/2026-09-{d:02d}" for d in range(1, 11)] * 120)   # > 500 keys, duplicates
    check("requeue keys chunked", n == 10, str(n))
    n = st.requeue_with([Task("x", "k/2026-09-15", "iss", -5, {"a": 1})])
    check("requeue_with", n == 1 and st.claim("iss", ["x"]).p == {"a": 1})
    t2 = st.claim("iss", ["x"])
    att = t2.attempts
    st.release(t2, 3600, "later")
    row = st.db.execute("SELECT status, attempts, not_before FROM tasks WHERE dataset='x' AND key=?",
                        (t2.key,)).fetchone()
    check("release keeps attempts", row[0] == "pending" and row[1] == att - 1 and row[2] is not None, str(row))
    note = st.db.execute("SELECT note FROM tasks WHERE dataset='x' AND key='k/2026-09-03'").fetchone()
    check("done note stored", note is not None)
    st.kv_set("a", 1)
    st.kv_delete("a")
    check("kv_delete", st.kv_get("a") is None)

    # cli list parsing (PowerShell strips quotes)
    check("opts json", _opts(['x=["a","b"]', "n=5"]) == {"x": ["a", "b"], "n": 5})
    check("opts bare list", _opts(["x=[a,b]", "i=[1,60]"]) == {"x": ["a", "b"], "i": [1, 60]})

    await c.aclose()
    st.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    a = ap.parse_args()
    root = Path(a.root) if a.root else Path(tempfile.mkdtemp(prefix="moexdata-fw-"))
    try:
        asyncio.run(main(root))
    finally:
        if not a.root:
            shutil.rmtree(root, ignore_errors=True)
    print(f"\n{'FAIL: ' + ', '.join(FAIL) if FAIL else 'ALL PASS'}")
    sys.exit(1 if FAIL else 0)
