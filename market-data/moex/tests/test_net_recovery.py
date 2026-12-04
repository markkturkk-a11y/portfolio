#!/usr/bin/env python3
"""Offline checks of the network-reset recovery (D-035), on the Windows ProactorEventLoop the collectors run on:
a failed event-loop self-pipe makes every new connection time out (reproduced), aio.run re-arms it, http.Client
recovers by itself after a streak of network errors, and the live collector exits with code 3 when nothing helps.

    python moex_data/tests/test_net_recovery.py --root <scratch dir containing 'agent_tests'>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from moexdata import aio, http, live
from moexdata.config import paths

FAIL = []


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not ok else ""))
    if not ok:
        FAIL.append(name)


class _Json(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": {"columns": ["a"], "data": [[1]]}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


async def break_self_pipe() -> None:
    """What WinError 1236 did on 2026-10-04: the pending overlapped recv on the self-pipe fails with an OSError."""
    loop = asyncio.get_running_loop()
    loop._ssock.close()                       # the pending recv completes with an error -> _loop_self_reading gives up
    await asyncio.sleep(0.2)


async def scenario_bug() -> bool:
    """No guard: after the failure thread-pool results no longer reach the loop. (Left broken, even asyncio.run's own
    shutdown hangs: it waits for the executor through call_soon_threadsafe -- so repair it before returning.)"""
    await break_self_pipe()
    ok = await aio.responsive(2.0)
    aio.rearm_self_pipe(asyncio.get_running_loop())
    return ok


async def scenario_guard() -> bool:
    await break_self_pipe()
    return await aio.responsive(2.0)


async def scenario_client(port: int) -> dict:
    """No guard installed (like an in-process caller): the client itself must notice and repair the loop."""
    await break_self_pipe()
    c = http.Client("iss", rate=50, timeout=2, max_attempts=6)
    c.base = f"http://localhost:{port}/iss"      # a host name: every new connection needs getaddrinfo (thread pool)
    old_pool = c._http
    t0 = time.monotonic()
    try:
        doc = await c.get("/x")
        ok = "ok" in doc
    except Exception as e:                        # noqa: BLE001
        ok = False
        doc = repr(e)
    res = {"ok": ok, "doc": doc, "recoveries": c.recoveries, "streak": c.net_streak, "s": time.monotonic() - t0,
           "pool_replaced": c._http is not old_pool, "retired": len(c._retired)}
    await c.aclose()
    res["retired_after_close"] = len(c._retired)
    return res


async def scenario_live_watchdog(root: Path) -> int:
    p = paths(str(root))
    client = SimpleNamespace(net_streak=live.NET_DEAD_STREAK, last_answer=time.monotonic() - live.NET_DEAD_S - 1,
                             recoveries=2, stats=SimpleNamespace(requests=0))
    a = SimpleNamespace(flush_every=60.0, ignore_hours=False, closed_probe=600.0)
    col = live.Collector(p, client, a)
    col.day = live.now_msk().date()               # no calendar / universe refresh (that would need the network)
    await asyncio.wait_for(col.loop(p.state / "stop-live-test"), 10)
    return col.exit_code


def main(root: Path) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("asyncio").setLevel(logging.CRITICAL)      # the expected self-pipe error, logged by asyncio
    check("Windows ProactorEventLoop is the default (the loop the collectors run on)",
          isinstance(asyncio.new_event_loop(), getattr(asyncio, "ProactorEventLoop", ())))

    check("bug reproduced: after a self-pipe failure thread-pool results do not wake a plain asyncio loop",
          asyncio.run(scenario_bug()) is False)
    check("aio.run re-arms the self-pipe: the loop stays responsive", aio.run(scenario_guard()) is True)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Json)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = asyncio.run(scenario_client(srv.server_address[1]))
    finally:
        srv.shutdown()
    check("http.Client gets its answer after the loop broke (self-repair after a streak)", r["ok"], str(r))
    check("exactly one recovery, after NET_RECOVER_STREAK errors", r["recoveries"] == 1, str(r))
    check("connection pool replaced, old pool kept until its timeout, closed by aclose()",
          r["pool_replaced"] and r["retired"] == 1 and r["retired_after_close"] == 0, str(r))
    check("streak reset by the answer", r["streak"] == 0, str(r))

    code = aio.run(scenario_live_watchdog(root))
    check("live collector exits with code 3 when there is no HTTP answer for NET_DEAD_S", code == 3, str(code))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    a = ap.parse_args()
    assert "agent_tests" in a.root.replace("\\", "/") and not a.root.lower().startswith("d:"), "scratch root only"
    root = Path(a.root)
    shutil.rmtree(root, ignore_errors=True)
    main(root)
    print("\nPASS" if not FAIL else f"\nFAIL: {FAIL}")
    sys.exit(1 if FAIL else 0)
