"""One connection to a MetaTrader 5 terminal, shared by the data and execution
clients of a node.

The MetaTrader5 package is a blocking, process-global API (one terminal per
process, not thread-safe), so every call goes through a single worker thread
and is awaited from the event loop.

When the IPC link to the terminal breaks (terminal restarted or closed, error
codes RES_E_INTERNAL_FAIL_*), the gateway re-initializes it and repeats the
call once -- except order_send, which is never repeated: the first attempt may
have reached the server, and a resend could double an order.
"""
from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from nautilus_trader.common.component import Logger

_mt5_override: Any = None

_IPC_FAILURES = range(-10005, -9999)     # RES_E_INTERNAL_FAIL .. _TIMEOUT
_NO_RETRY = {"initialize", "shutdown", "last_error", "order_send"}
_RECONNECT_EVERY_SECS = 5.0


def set_mt5_module(module: Any) -> None:
    """Swap the MetaTrader5 package for a stand-in (tests: fake_terminal)."""
    global _mt5_override
    _mt5_override = module
    MT5Gateway._instances.clear()


def _load_mt5():
    if _mt5_override is not None:
        return _mt5_override
    import MetaTrader5
    return MetaTrader5


class MT5Error(RuntimeError):
    pass


class MT5Gateway:
    _instances: dict[tuple, MT5Gateway] = {}

    @classmethod
    def shared(cls, terminal_path: str | None, login: int | None, password: str | None,
               server: str | None, timeout_ms: int) -> MT5Gateway:
        key = (terminal_path, login, server)
        gw = cls._instances.get(key)
        if gw is None:
            gw = cls._instances[key] = cls(terminal_path, login, password, server, timeout_ms)
        return gw

    def __init__(self, terminal_path, login, password, server, timeout_ms):
        self.mt5 = _load_mt5()
        self._kwargs = {k: v for k, v in (("path", terminal_path), ("login", login),
                                          ("password", password), ("server", server),
                                          ("timeout", timeout_ms)) if v is not None}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mt5")
        self._users = 0
        self._lock = asyncio.Lock()
        self._last_reconnect = 0.0
        self._log = Logger("MT5Gateway")
        self.reconnects = 0
        self.provider = None     # the shared MT5InstrumentProvider, set by the factories

    async def _raw(self, fn: str, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: getattr(self.mt5, fn)(*args, **kwargs))

    async def call(self, fn: str, *args, **kwargs):
        res = await self._raw(fn, *args, **kwargs)
        if res is None and self._users > 0 and fn not in {"initialize", "shutdown", "last_error"}:
            code, msg = await self._raw("last_error")
            if code in _IPC_FAILURES and await self._reconnect(f"{fn}: {code} {msg}") and fn not in _NO_RETRY:
                res = await self._raw(fn, *args, **kwargs)
        return res

    async def _reconnect(self, why: str) -> bool:
        now = time.monotonic()
        if now - self._last_reconnect < _RECONNECT_EVERY_SECS:
            return False
        self._last_reconnect = now
        self._log.warning(f"Terminal link lost ({why}); re-initializing")
        await self._raw("shutdown")
        ok = await self._raw("initialize", **self._kwargs)
        if ok:
            self.reconnects += 1
            self._log.info("Terminal link restored")
        else:
            self._log.error(f"Re-initialize failed: {await self._raw('last_error')}")
        return bool(ok)

    async def connect(self) -> None:
        async with self._lock:
            if self._users == 0:
                ok = await self._raw("initialize", **self._kwargs)
                if not ok:
                    err = await self._raw("last_error")
                    raise MT5Error(f"MetaTrader5.initialize failed: {err}")
            self._users += 1

    async def disconnect(self) -> None:
        async with self._lock:
            if self._users == 0:
                return
            self._users -= 1
            if self._users == 0:
                await self._raw("shutdown")

    async def last_error(self):
        return await self._raw("last_error")

    async def broker_connected(self) -> bool | None:
        """Whether the terminal is connected to the trade server (None: unknown)."""
        ti = await self.call("terminal_info")
        return None if ti is None else bool(ti.connected)
