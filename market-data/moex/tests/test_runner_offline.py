#!/usr/bin/env python3
"""Offline checks of the lane runner (no network): the lane lock is atomic and takes over stale locks; a second
instance does not touch the live lane's running tasks or stop file; transient errors in a row are an outage (the task
keeps its attempts), not a failed task.

    python moex_data/tests/test_runner_offline.py --root <scratch dir containing 'agent_tests'>
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path

from moexdata import runner
from moexdata.config import paths
from moexdata.datasets import REGISTRY
from moexdata.datasets.base import Dataset, register
from moexdata.http import TransientError
from moexdata.state import State, Task

FAIL = []


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not ok else ""))
    if not ok:
        FAIL.append(name)


@register
class _Boom(Dataset):
    name = "zz_boom"
    lane = "local"
    description = "test: always raises a transient error"

    async def plan(self, ctx, opts):
        return []

    async def run(self, ctx, task):
        raise TransientError("connection reset (test)")


async def main(root: Path):
    p = paths(root)
    p.state.mkdir(parents=True, exist_ok=True)
    p.logs.mkdir(parents=True, exist_ok=True)
    lock_path = p.state / "lane-local.lock"

    # 1. atomic lock, second holder refused, released on exit
    with runner.LaneLock(lock_path):
        try:
            with runner.LaneLock(lock_path):
                check("second lock on a live lane is refused", False)
        except runner.LaneBusy:
            check("second lock on a live lane is refused", True)
        check("lock file holds our pid", lock_path.read_text().strip() == str(os.getpid()))
    check("lock file removed on exit", not lock_path.exists())

    # 2. a stale lock (dead pid) is taken over
    lock_path.write_text("999999")
    with runner.LaneLock(lock_path):
        check("stale lock (dead pid) taken over", lock_path.read_text().strip() == str(os.getpid()))

    # 3. a second run_lane while the lane is live leaves the running tasks and the stop file alone
    st = State(p.state / "tasks.sqlite")
    st.add([Task("zz_boom", "k1", "local", 0.0, {}, 0)])
    t = st.claim("local", ["zz_boom"])
    check("task claimed (running)", t is not None and st.count(status="running") == 1)
    stop = p.state / "stop-local"
    stop.touch()
    with runner.LaneLock(lock_path):
        try:
            await runner.run_lane("local", 1, 1, root=str(root))
            check("second run_lane is refused", False)
        except runner.LaneBusy:
            check("second run_lane is refused", True)
    check("running task untouched by the second instance", st.count(status="running") == 1)
    check("stop file untouched by the second instance", stop.exists())
    stop.unlink()

    # 4. outage breaker: 5+ transient errors in a row do not burn a task's attempts to 'failed'
    st.release(t, 0)
    st.add([Task("zz_boom", f"k{i}", "local", 0.0, {}, 0) for i in range(2, 9)])
    task = asyncio.create_task(runner.run_lane("local", 1, 1, ["zz_boom"], str(root), max_tasks=12, until_empty=False,
                                               watch_code=False))
    await asyncio.sleep(4)
    stop.touch()
    await asyncio.wait_for(task, 30)
    failed = st.count(status="failed")
    check("no task failed permanently during the simulated outage", failed == 0, f"failed={failed}")
    check("outage was recognised (tasks released with an 'outage' note)",
          st.db.execute("SELECT count(*) FROM tasks WHERE error LIKE 'outage:%'").fetchone()[0] >= 1)
    st.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    a = ap.parse_args()
    assert "agent_tests" in a.root.replace("\\", "/") and not a.root.lower().startswith("d:"), "scratch root only"
    root = Path(a.root)
    shutil.rmtree(root, ignore_errors=True)
    asyncio.run(main(root))
    print("\nPASS" if not FAIL else f"\nFAIL: {FAIL}")
    sys.exit(1 if FAIL else 0)
