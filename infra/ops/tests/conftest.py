"""Run these tests without a MetaTrader 5 terminal.

The MetaTrader5 package exists only for Windows. Every test replaces `<module>.mt5` with its own fake; the only
value read at import time is TIMEFRAME_M1 (data_collector.py), so off Windows a module with that constant is
enough, and an unpatched call fails loudly. Added for the public repository (December 2026).
"""
import sys
import types

try:
    import MetaTrader5  # noqa: F401
except ImportError:
    _mt5 = types.ModuleType("MetaTrader5")
    _mt5.TIMEFRAME_M1 = 1
    sys.modules["MetaTrader5"] = _mt5

import pytest


@pytest.fixture(autouse=True)
def _log_dir_in_tmp(tmp_path, monkeypatch):
    """Keep log files out of the source tree: data_collector and trade_notifier write to infra/ops/logs/ by default."""
    import data_collector
    import trade_notifier

    monkeypatch.setattr(data_collector, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(trade_notifier, "ERROR_LOG", tmp_path / "logs" / "trade_notifier.log")
