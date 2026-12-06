"""Lane runner: N async workers claim tasks of one lane from the shared queue and execute them.

Lanes (one process each; a lock file prevents two processes on the same lane):
    iss    main collection on iss.moex.com
    ticks  tick history on iss.moex.com (its own rate budget, BACKFILL_PLAN track T)
    apim   AlgoPack / token endpoints on apim.moex.com
Errors: AccessDenied / NotFound are permanent (task -> failed); transient errors, IncompleteData and unexpected
exceptions are retried with a growing delay, up to 6 attempts. RetryLater (data not published yet) and
TokenRejected (apim 401) put the task back without spending an attempt. Stop gracefully by creating
<root>/state/stop-<lane> (workers finish their current task) or with Ctrl+C. When any .py file of the package
changes on disk the lane finishes its current tasks and exits with code 3 so the launcher loop
(moex_data/tools/lane.ps1) restarts it on the new code.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import traceback
from pathlib import Path

from .config import paths as get_paths, token
from .datasets import REGISTRY, Ctx
from .datasets.base import RetryLater
import httpx

from .http import AccessDenied, Client, NotFound, TokenRejected, TransientError
from .state import State

log = logging.getLogger("moexdata.runner")

ENV_STREAK = 5          # this many transient errors in a row (no task finished in between) = an outage, not a bad task


def _incident(p, lane: str, t, msg: str) -> None:
    """One line per permanently failed task, so the final failures can be reviewed (and requeued) later."""
    try:
        with open(p.logs / "incidents.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {lane} {t.dataset} {t.key} attempt={t.attempts} {msg}\n")
    except OSError:
        pass

# 'local' = CPU-only datasets (bars from ticks, verification): no network budget of its own
LANE_HOST = {"iss": "iss", "ticks": "iss", "apim": "apim", "local": None}


def setup_logging(logfile: Path | None = None, level=logging.INFO) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    if logfile:
        logfile.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(logfile, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    logging.getLogger("httpx").setLevel(logging.WARNING)


_HELD: set[str] = set()      # lock files held by this process


class LaneBusy(RuntimeError):
    """Another process already runs this lane."""


class LaneLock:
    """PID lock file, created atomically (O_EXCL). A lock whose PID is dead, or was reused by a non-python process
    (after a crash / reboot), is stale and taken over."""

    def __init__(self, path: Path):
        self.path = path

    def _holder(self) -> int:
        try:
            return int(self.path.read_text().strip() or 0)
        except (ValueError, OSError):
            return 0

    def __enter__(self):
        for _ in range(5):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                pid = self._holder()
                if str(self.path) in _HELD or (pid and pid != os.getpid() and _alive(pid) and _is_python(pid)):
                    raise LaneBusy(f"lane already running (pid {pid}); lock {self.path}")
                try:
                    self.path.unlink()          # stale
                except OSError:
                    pass
                continue
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            _HELD.add(str(self.path))
            return self
        raise LaneBusy(f"cannot take the lane lock {self.path}")

    def __exit__(self, *exc):
        _HELD.discard(str(self.path))
        if self._holder() == os.getpid():
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass


def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259                                     # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _is_python(pid: int) -> bool:
    """True when the process image is python*.exe (a reused PID of another program is not a lane). Unknown -> True."""
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return True
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return True
        return os.path.basename(buf.value).lower().startswith("python")
    finally:
        k.CloseHandle(h)


async def run_lane(lane: str, rate: float, workers: int, datasets: list[str] | None = None,
                   root: str | None = None, max_tasks: int | None = None, until_empty: bool = True,
                   apim_rate: float = 5.0, watch_code: bool = True) -> dict:
    """watch_code=False for in-process callers (tests, daily): no exit-3 reload when other code changes."""
    p = get_paths(root)
    # the lane lock comes FIRST: a second instance must not touch the live lane's stop file or its running tasks
    lock = LaneLock(p.state / f"lane-{lane}.lock")
    lock.__enter__()
    try:
        return await _run_lane_locked(p, lane, rate, workers, datasets, max_tasks, until_empty, apim_rate, watch_code)
    finally:
        lock.__exit__(None, None, None)


async def _run_lane_locked(p, lane: str, rate: float, workers: int, datasets, max_tasks, until_empty, apim_rate,
                           watch_code) -> dict:
    stop_file = p.state / f"stop-{lane}"
    if stop_file.exists():
        stop_file.unlink()
    state = State(p.state / "tasks.sqlite")
    reset = state.reset_running(lane)
    if reset:
        log.info("reset %d tasks left running by a previous run", reset)
    clients: dict[str, Client] = {}
    host = LANE_HOST[lane]
    if host is not None:
        clients[host] = Client(host, rate=rate if host != "apim" else apim_rate, max_connections=max(workers, 4))
    if host != "apim" and token():
        clients["apim"] = Client("apim", rate=apim_rate, max_connections=4)
    if host is None and lane == "local":
        clients["iss"] = Client("iss", rate=1)          # CPU-only lane: a slow client for rare lookups only
    counters = {"done": 0, "failed": 0, "retry": 0, "later": 0, "rows": 0}
    taken = 0
    idle = set()
    code_stamp = _code_mtime()
    flags = {"reload": False, "token": False}
    env = {"streak": 0, "pause_until": 0.0}      # transient-error circuit breaker (see the generic except below)
    # only tasks of registered datasets are claimed: a module added after this process started is picked up by the
    # automatic reload (code change -> graceful exit 3 -> the launcher restarts the lane)
    claimable = datasets or sorted(REGISTRY)

    def must_stop() -> bool:
        if stop_file.exists() or flags["reload"]:
            return True
        if watch_code and _code_mtime() > code_stamp:
            log.info("code changed on disk: finishing current tasks and exiting for a reload (exit code 3)")
            flags["reload"] = True
            return True
        return False

    async def worker(i: int):
        nonlocal taken
        while not must_stop():
            if max_tasks and taken >= max_tasks:
                return
            if env["pause_until"] > time.monotonic():
                await asyncio.sleep(5)
                continue
            t = state.claim(lane, claimable)
            if t is None:
                idle.add(i)
                if until_empty and len(idle) == workers and state.count(lane=lane, status="running") == 0:
                    pending = state.db.execute(
                        f"SELECT count(*) FROM tasks WHERE lane=? AND status='pending' AND dataset IN "
                        f"({','.join('?' * len(claimable))})", [lane, *claimable]).fetchone()[0]
                    if pending == 0 or datasets:
                        return
                await asyncio.sleep(5)
                continue
            idle.discard(i)
            taken += 1
            ds = REGISTRY[t.dataset]
            ctx = Ctx(p, state, clients)
            t0 = time.monotonic()
            try:
                rows = await ds.run(ctx, t)
                notes = ctx.extra.get("notes") or []
                if ctx.extra.get("note"):
                    notes = [ctx.extra["note"], *notes]
                note = "; ".join(map(str, notes))
                state.done(t, rows, ctx.requests, note)
                env["streak"] = 0
                counters["done"] += 1
                counters["rows"] += rows
                (log.info if note else log.debug)("done %s %s rows=%d req=%d %.1fs %s", t.dataset, t.key, rows,
                                                  ctx.requests, time.monotonic() - t0, note)
            except RetryLater as e:
                state.release(t, e.seconds, f"later: {e}")
                counters["later"] += 1
                log.info("later (%ds) %s %s: %s", e.seconds, t.dataset, t.key, str(e)[:200])
            except TokenRejected as e:
                state.release(t, 600, f"TokenRejected: {e}")
                if not flags["token"]:
                    flags["token"] = True
                    log.error("apim token rejected (401): stopping lane %s; renew MOEX_TOKEN in .env", lane)
                    if lane == "apim":
                        stop_file.touch()
            except (AccessDenied, NotFound) as e:
                state.fail(t, f"{type(e).__name__}: {e}", None)
                _incident(p, lane, t, f"{type(e).__name__}: {str(e)[:300]}")
                counters["failed"] += 1
                log.warning("FAILED (permanent) %s %s: %s", t.dataset, t.key, e)
            except asyncio.CancelledError:
                state.fail(t, "cancelled", 1)
                raise
            except Exception as e:
                if isinstance(e, (TransientError, httpx.TransportError)):
                    env["streak"] += 1
                    if env["streak"] >= ENV_STREAK:
                        # the network / ISS itself is down, not this task: do not burn the task's attempts, pause the lane
                        env["pause_until"] = time.monotonic() + min(900, 30 * 2 ** min(env["streak"] - ENV_STREAK, 5))
                        state.release(t, 120, f"outage: {type(e).__name__}: {str(e)[:200]}")
                        counters["later"] += 1
                        log.warning("outage suspected (%d transient errors in a row, last %s %s): lane paused %.0fs",
                                    env["streak"], t.dataset, t.key, env["pause_until"] - time.monotonic())
                        continue
                delay = 60 * t.attempts
                state.fail(t, f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}", delay)
                counters["retry"] += 1
                log.warning("retry in %ds (attempt %d) %s %s: %s: %s", delay, t.attempts, t.dataset, t.key,
                            type(e).__name__, str(e)[:300])
                if t.attempts >= 6:
                    _incident(p, lane, t, f"{type(e).__name__}: {str(e)[:300]}")

    async def reporter():
        last = time.monotonic()
        last_req = sum(c.stats.requests for c in clients.values())
        while True:
            await asyncio.sleep(60)
            now = time.monotonic()
            req = sum(c.stats.requests for c in clients.values())
            rps = (req - last_req) / (now - last)
            last, last_req = now, req
            pend = state.count(lane=lane, status="pending")
            log.info("lane %s: done %d, retry %d, failed %d, rows %d, %.2f req/s, pending %d, http %s", lane,
                     counters["done"], counters["retry"], counters["failed"], counters["rows"], rps, pend,
                     {h: c.stats.as_dict() for h, c in clients.items()})

    log.info("lane %s start: rate %.1f req/s, %d workers, datasets %s", lane, rate, workers, datasets or "all")
    rep = asyncio.create_task(reporter())
    try:
        await asyncio.gather(*(worker(i) for i in range(workers)))
    finally:
        rep.cancel()
        for c in clients.values():
            await c.aclose()
        state.close()
    counters["reload"] = flags["reload"]
    log.info("lane %s finished: %s", lane, counters)
    return counters


def _code_mtime() -> float:
    """Newest modification time of the code this process runs: every loaded moexdata module plus every file in
    datasets/ (a new dataset module must trigger a reload too). Edits to tools a lane never imports (daily.py,
    qscalp.py, live.py, ...) do not restart the lanes."""
    import sys as _sys
    files = {Path(m.__file__) for name, m in list(_sys.modules.items())
             if name.startswith("moexdata") and getattr(m, "__file__", None)}
    files |= set((Path(__file__).resolve().parent / "datasets").glob("*.py"))
    mt = 0.0
    for f in files:
        try:
            mt = max(mt, f.stat().st_mtime)
        except OSError:          # a module file removed on disk: that is a change too
            return float("inf")
    return mt
