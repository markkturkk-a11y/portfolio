"""Configs of the MT5 data and execution clients.

The connection fields are repeated in both (msgspec configs don't mix in); the
two clients of one node must point at the same terminal -- they share it.
login/password/server may stay None when the terminal is already logged in.
"""
from __future__ import annotations

from nautilus_trader.config import LiveDataClientConfig, LiveExecClientConfig


class MT5DataClientConfig(LiveDataClientConfig, frozen=True):
    terminal_path: str | None = None
    login: int | None = None
    password: str | None = None
    server: str | None = None
    timeout_ms: int = 60_000
    server_timezone: str = "ny+7"          # see common.ServerTime
    symbols: tuple[str, ...] = ("EURUSD",)
    bar_poll_secs: float = 1.0
    quote_poll_secs: float = 0.5
    # closed bars re-sent when a bar subscription starts (subscribers dedupe);
    # longer stalls are caught up in full
    catchup_bars: int = 5
    health_check_secs: float = 10.0        # trade-server connection check


class MT5ExecClientConfig(LiveExecClientConfig, frozen=True):
    terminal_path: str | None = None
    login: int | None = None
    password: str | None = None
    server: str | None = None
    timeout_ms: int = 60_000
    server_timezone: str = "ny+7"
    symbols: tuple[str, ...] = ("EURUSD",)
    magic: int = 234018                    # tags every order; only these are managed
    deviation_points: int = 20             # max slippage for market orders
    poll_secs: float = 1.0                 # deal / order-state polling
    account_refresh_secs: float = 30.0
    history_lookback_hours: int = 72       # deals window scanned each poll
    allow_real: bool = False               # refuse to connect to a real account unless set
