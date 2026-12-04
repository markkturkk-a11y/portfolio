"""Command line.

    python -m moexdata plan <dataset> [-o key=value ...]     enumerate tasks into the queue
    python -m moexdata run --lane iss|ticks|apim [--rate 5] [--workers 4] [--dataset a,b] [--max-tasks N]
    python -m moexdata status                               queue summary per lane/dataset/status
    python -m moexdata requeue <dataset> [--failed-only]    send done/failed tasks back to pending
    python -m moexdata datasets                             list registered datasets
Option values are parsed as JSON when possible (-o intervals=[1,60] -o top_n=150), else kept as strings.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from . import aio
from .config import paths as get_paths, token
from .datasets import REGISTRY, Ctx
from .http import Client
from .runner import LaneBusy, run_lane, setup_logging
from .state import State

log = logging.getLogger("moexdata.cli")


def _opts(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs or []:
        k, v = pair.split("=", 1)
        try:
            out[k] = json.loads(v)
        except ValueError:
            if v.startswith("[") and v.endswith("]"):
                # Windows PowerShell 5.1 strips the quotes of -o x=["a","b"] -> [a,b]
                items = [s.strip().strip("'\"") for s in v[1:-1].split(",") if s.strip()]
                out[k] = [int(s) if s.lstrip("-").isdigit() else s for s in items]
            else:
                out[k] = v
    return out


async def _plan(dataset: str, opts: dict, root: str | None) -> None:
    p = get_paths(root)
    state = State(p.state / "tasks.sqlite")
    clients = {"iss": Client("iss", rate=5)}
    if token():
        clients["apim"] = Client("apim", rate=5)
    ctx = Ctx(p, state, clients)
    try:
        tasks = await REGISTRY[dataset].plan(ctx, **opts)
        new = state.add(tasks, replace_pending=bool(opts.get("replace_pending")))
        log.info("plan %s %s: %d tasks, %d new (%d requests)", dataset, opts, len(tasks), new, ctx.requests)
        for e in ctx.extra.get("plan_errors", []):
            log.warning("plan error: %s", e)
    finally:
        for c in clients.values():
            await c.aclose()
        state.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="moexdata")
    ap.add_argument("--root", default=None, help="data root (default MOEX_DATA_ROOT or D:\\moex_data)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("plan")
    sp.add_argument("dataset")
    sp.add_argument("-o", "--opt", action="append", default=[])
    sr = sub.add_parser("run")
    sr.add_argument("--lane", required=True, choices=["iss", "ticks", "apim", "local"])
    sr.add_argument("--rate", type=float, default=5.0)
    sr.add_argument("--apim-rate", type=float, default=5.0)
    sr.add_argument("--workers", type=int, default=4)
    sr.add_argument("--dataset", default=None)
    sr.add_argument("--max-tasks", type=int, default=None)
    sr.add_argument("--forever", action="store_true", help="keep polling when the queue is empty")
    sub.add_parser("status")
    sq = sub.add_parser("requeue")
    sq.add_argument("dataset")
    sq.add_argument("--failed-only", action="store_true")
    sq.add_argument("--keys", default=None, help="comma-separated task keys")
    sq.add_argument("--since", default=None, help="keys >= this (e.g. shares/2026-09-01)")
    sq.add_argument("--until", default=None, help="keys <= this")
    sub.add_parser("datasets")
    a = ap.parse_args(argv)
    p = get_paths(a.root)

    if a.cmd == "run":
        setup_logging(p.logs / f"lane-{a.lane}.log")
        datasets = a.dataset.split(",") if a.dataset else None
        try:
            res = aio.run(run_lane(a.lane, a.rate, a.workers, datasets, a.root, a.max_tasks, not a.forever,
                                       a.apim_rate))
        except LaneBusy as e:
            logging.getLogger("moexdata.cli").warning("%s: nothing to do", e)
            return 0
        except Exception:
            logging.getLogger("moexdata.cli").exception("lane %s crashed", a.lane)   # into lane-*.log with the traceback
            raise
        return 3 if res.get("reload") else 0          # 3 = restart me on the new code (tools/lane.ps1)
    setup_logging(p.logs / "cli.log")
    if a.cmd == "plan":
        if a.dataset not in REGISTRY:
            print(f"unknown dataset {a.dataset}; known: {sorted(REGISTRY)}")
            return 2
        aio.run(_plan(a.dataset, _opts(a.opt), a.root))
    elif a.cmd == "status":
        st = State(p.state / "tasks.sqlite")
        print(f"{'lane':6} {'dataset':22} {'status':8} {'tasks':>8} {'rows':>14} {'requests':>10}")
        for lane, ds, status, n, rows, req in st.summary():
            print(f"{lane:6} {ds:22} {status:8} {n:8d} {rows:14,d} {req:10,d}")
    elif a.cmd == "requeue":
        st = State(p.state / "tasks.sqlite")
        n = st.requeue(a.dataset, keys=a.keys.split(",") if a.keys else None,
                       statuses=("failed",) if a.failed_only else ("done", "failed"), since=a.since, until=a.until)
        print(f"requeued {n}")
    elif a.cmd == "datasets":
        for name, ds in sorted(REGISTRY.items()):
            print(f"{name:22} lane={ds.lane:6} {ds.description}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
