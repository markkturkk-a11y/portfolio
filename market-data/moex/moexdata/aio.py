"""asyncio hardening for the long-running collectors (lanes, live, daily, qscalp) on Windows.

The failure (seen 2026-10-04 20:51, D-035): a network reset (the VPN client restarting its TUN adapter) aborted the
ProactorEventLoop's internal self-pipe socket (WinError 1236). CPython 3.12 `_loop_self_reading` then logs
"Error on reading from the event loop self pipe" and never re-arms the read, so `call_soon_threadsafe` no longer wakes
the loop. Every thread-pool result -- getaddrinfo for each new connection -- is only noticed when a timer fires, i.e.
when the request's own timeout fires: every request ends in ConnectTimeout, forever, while the network is fine.

`run()` (use it instead of asyncio.run) installs an exception handler that re-creates and re-arms the self-pipe when
that error is reported. `responsive()` tells whether thread-pool results reach the loop; the HTTP client uses it after
a streak of network errors and re-arms the pipe itself if the handler was not installed (in-process callers, tests).
"""
from __future__ import annotations

import asyncio
import logging
import signal
import threading
import time

log = logging.getLogger("moexdata.aio")

SELF_PIPE_MSG = "Error on reading from the event loop self pipe"


def rearm_self_pipe(loop: asyncio.AbstractEventLoop) -> bool:
    """Re-create the proactor loop's self-pipe and restart reading it. False if the loop is not a proactor loop (the
    selector loop keeps its reader registered and needs nothing) or its private API changed."""
    if not all(hasattr(loop, a) for a in ("_close_self_pipe", "_make_self_pipe", "_loop_self_reading", "_csock")):
        return False
    try:
        loop._close_self_pipe()
        loop._make_self_pipe()
        if threading.current_thread() is threading.main_thread():
            try:                                  # Ctrl+C wakeup: BaseProactorEventLoop.__init__ points it at _csock
                signal.set_wakeup_fd(loop._csock.fileno())
            except ValueError:
                pass
        loop.call_soon(loop._loop_self_reading)
    except Exception as e:                        # noqa: BLE001 -- a failed repair is reported, the caller decides
        log.error("could not re-arm the event loop self-pipe: %r", e)
        return False
    log.warning("event loop self-pipe re-armed (it had failed: thread results were no longer waking the loop)")
    return True


def _handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    loop.default_exception_handler(context)
    if context.get("message") == SELF_PIPE_MSG:
        rearm_self_pipe(loop)


def harden(loop: asyncio.AbstractEventLoop | None = None) -> None:
    (loop or asyncio.get_running_loop()).set_exception_handler(_handler)


async def _hardened(coro):
    harden()
    return await coro


def run(coro):
    """asyncio.run with the self-pipe guard installed."""
    return asyncio.run(_hardened(coro))


async def responsive(timeout: float = 5.0) -> bool:
    """True when a thread-pool job's result reaches the loop within `timeout` (a healthy loop: ~50 ms). The job sleeps
    50 ms so that it finishes while the loop waits for events: an instant job can be picked up by a loop iteration
    that was running anyway, and a broken loop would look healthy."""
    try:
        await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, time.sleep, 0.05), timeout)
        return True
    except asyncio.TimeoutError:
        return False
