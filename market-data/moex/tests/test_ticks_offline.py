#!/usr/bin/env python3
"""Offline checks of the ticks dataset: a false empty page after a full page is not the end of the day; an empty day
that the daily history shows as traded is a fault (RetryLater weekly), not "no trades".

    python moex_data/tests/test_ticks_offline.py --root <scratch dir containing 'agent_tests'>
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq

from moexdata.config import paths
from moexdata.datasets.base import IncompleteData, RetryLater
from moexdata.datasets.ticks import Ticks, _history_activity
from moexdata.state import Task

FAIL = []
COLS = ["TRADENO", "TRADETIME", "SECID", "PRICE", "QUANTITY"]


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not ok else ""))
    if not ok:
        FAIL.append(name)


def page(first: int, n: int) -> dict:
    return {"trades": {"columns": COLS, "data": [[first + i, "10:00:00", "SBER", 1.0, 1] for i in range(n)]}}


EMPTY = {"trades": {"columns": COLS, "data": []}}


def fake_ctx(p, answers):
    calls = []

    async def get(host, path, params):
        calls.append(dict(params))
        return answers(params)

    return SimpleNamespace(paths=p, extra={}, get=get, calls=calls)


def task(market="shares", engine="stock", date="2026-03-02"):
    return Task("ticks", f"{market}/{date}", "ticks", 0.0, {"market": market, "engine": engine, "date": date}, 0)


async def main(root: Path):
    p = paths(root)
    ds = Ticks()

    # 1. false empty page after a full one: the confirming request finds rows -> IncompleteData
    def a1(q):
        if "tradeno" not in q:
            return page(1, 5000)
        return page(5001, 10) if q.get("iss.only") else EMPTY
    try:
        await ds.run(fake_ctx(p, a1), task(date="2026-03-03"))
        check("false empty page after a full page is detected", False)
    except IncompleteData:
        check("false empty page after a full page is detected", True)

    # 2. a genuine end of day (empty page confirmed empty) is written
    def a2(q):
        return page(1, 5000) if "tradeno" not in q else EMPTY
    ctx = fake_ctx(p, a2)
    n = await ds.run(ctx, task(date="2026-03-04"))
    check("full page + confirmed empty page ends the day", n == 5000, f"rows={n}")

    # 3. empty day, history shows trading -> RetryLater(weekly)
    d = dt.date(2026, 3, 5)
    hf = p.lake / "history" / "engine=stock" / "market=shares" / "year=2026" / "2026-03.parquet"
    hf.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"tradedate": pa.array([d], pa.date32()), "numtrades": pa.array([100.0])}), hf)
    check("history activity is read", _history_activity(SimpleNamespace(paths=p), "stock", "shares", d) == 100.0)
    try:
        await ds.run(fake_ctx(p, lambda q: EMPTY), task(date="2026-03-05"))
        check("empty ticks on a traded day is not accepted", False)
    except RetryLater as e:
        check("empty ticks on a traded day is not accepted", e.seconds >= 86400, str(e.seconds))

    # 4. empty day with no history activity is a genuine empty day
    n = await ds.run(fake_ctx(p, lambda q: EMPTY), task(date="2026-03-06"))
    check("empty day without history activity is accepted as no trades", n == 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    a = ap.parse_args()
    assert "agent_tests" in a.root.replace("\\", "/") and not a.root.lower().startswith("d:"), "scratch root only"
    root = Path(a.root)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    asyncio.run(main(root))
    print("\nPASS" if not FAIL else f"\nFAIL: {FAIL}")
    sys.exit(1 if FAIL else 0)
