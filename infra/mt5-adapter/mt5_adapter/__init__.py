"""MetaTrader 5 adapter for NautilusTrader (data + execution, hedging accounts).

    from mt5_adapter import (MT5DataClientConfig, MT5ExecClientConfig,
                             MT5LiveDataClientFactory, MT5LiveExecClientFactory)
    from mt5_adapter.sandbox import MT5SandboxExecClientFactory, sandbox_exec_config

Venue "MT5"; instrument ids are "<MT5 symbol>.MT5" (e.g. EURUSD.MT5); bars are
BID bars, e.g. "EURUSD.MT5-1-HOUR-BID-EXTERNAL". See execution.py for how
orders map onto MT5, sandbox.py for paper trading on MT5 data.
"""
from .common import VENUE, ServerTime, instrument_id
from .config import MT5DataClientConfig, MT5ExecClientConfig
from .factories import MT5LiveDataClientFactory, MT5LiveExecClientFactory
from .gateway import MT5Gateway, set_mt5_module

__all__ = [
    "VENUE", "ServerTime", "instrument_id",
    "MT5DataClientConfig", "MT5ExecClientConfig",
    "MT5LiveDataClientFactory", "MT5LiveExecClientFactory",
    "MT5Gateway", "set_mt5_module",
]
