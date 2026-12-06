"""Factories wiring the MT5 clients into a Nautilus TradingNode.

Data and execution clients configured with the same terminal/login share one
MT5Gateway (one terminal connection) and one instrument provider.
"""
from __future__ import annotations

from nautilus_trader.live.factories import LiveDataClientFactory, LiveExecClientFactory

from .config import MT5DataClientConfig, MT5ExecClientConfig
from .data import MT5DataClient
from .execution import MT5ExecutionClient
from .gateway import MT5Gateway
from .providers import MT5InstrumentProvider


def _gateway(config) -> MT5Gateway:
    gw = MT5Gateway.shared(config.terminal_path, config.login, config.password,
                           config.server, config.timeout_ms)
    if gw.provider is None:
        gw.provider = MT5InstrumentProvider(gw, config.symbols, config.instrument_provider)
    return gw


class MT5LiveDataClientFactory(LiveDataClientFactory):
    @staticmethod
    def create(loop, name: str, config: MT5DataClientConfig, msgbus, cache, clock) -> MT5DataClient:
        gw = _gateway(config)
        return MT5DataClient(loop, gw, msgbus, cache, clock, gw.provider, config, name)


class MT5LiveExecClientFactory(LiveExecClientFactory):
    @staticmethod
    def create(loop, name: str, config: MT5ExecClientConfig, msgbus, cache, clock) -> MT5ExecutionClient:
        gw = _gateway(config)
        return MT5ExecutionClient(loop, gw, msgbus, cache, clock, gw.provider, config, name)
