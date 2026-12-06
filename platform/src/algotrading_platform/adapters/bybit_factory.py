"""Glue between our BybitAccount and Nautilus' native Bybit adapter.

Nautilus ships a first-class Bybit integration (data + execution) under
``nautilus_trader.adapters.bybit``. We do NOT reimplement it — we only translate
a reserved :class:`AcquiredBybitAccount` into the native config objects and
register the factories on a TradingNode.

Historical klines for *backtesting* are a separate concern handled by
``algotrading_platform.data.bybit`` — the native adapter is live-only.
"""

from __future__ import annotations

from typing import Any

_VALID_ENVS = {"testnet", "demo", "mainnet"}
_VALID_PRODUCTS = {"spot", "linear", "inverse", "option"}


def _resolve_environment(name: str) -> Any:
    from nautilus_trader.adapters.bybit import BybitEnvironment

    key = (name or "demo").lower()
    if key not in _VALID_ENVS:
        raise ValueError(f"unknown Bybit environment: {name!r} (expected one of {_VALID_ENVS})")
    return getattr(BybitEnvironment, key.upper())


def _resolve_product(name: str) -> Any:
    from nautilus_trader.adapters.bybit import BybitProductType

    key = (name or "linear").lower()
    if key not in _VALID_PRODUCTS:
        raise ValueError(f"unknown Bybit product type: {name!r} (expected one of {_VALID_PRODUCTS})")
    return getattr(BybitProductType, key.upper())


def build_bybit_client_configs(account: Any) -> tuple[Any, Any]:
    """Return ``(data_client_config, exec_client_config)`` for a reserved account.

    ``account`` is an
    :class:`algotrading_platform.control_plane.account_manager.AcquiredBybitAccount`.
    """
    from nautilus_trader.adapters.bybit import (
        BybitDataClientConfig,
        BybitExecClientConfig,
    )
    from nautilus_trader.config import InstrumentProviderConfig

    environment = _resolve_environment(account.environment)
    product = _resolve_product(account.product_type)
    provider = InstrumentProviderConfig(load_all=True)

    data_cfg = BybitDataClientConfig(
        api_key=account.api_key or None,
        api_secret=account.api_secret or None,
        environment=environment,
        product_types=[product],
        instrument_provider=provider,
    )
    exec_cfg = BybitExecClientConfig(
        api_key=account.api_key or None,
        api_secret=account.api_secret or None,
        environment=environment,
        product_types=[product],
        instrument_provider=provider,
    )
    return data_cfg, exec_cfg


def attach_bybit_clients(node: Any, account: Any) -> None:
    """Register the native Bybit factories + client configs on a TradingNode.

    Unlike the MT5 adapter (manual client construction), Nautilus drives Bybit
    through factories. The client configs must already be present in the node's
    ``TradingNodeConfig`` (see ``BYBIT`` client name); here we only register the
    factory implementations so the node can instantiate them.
    """
    from nautilus_trader.adapters.bybit import (
        BYBIT,
        BybitLiveDataClientFactory,
        BybitLiveExecClientFactory,
    )

    node.add_data_client_factory(BYBIT, BybitLiveDataClientFactory)
    node.add_exec_client_factory(BYBIT, BybitLiveExecClientFactory)
