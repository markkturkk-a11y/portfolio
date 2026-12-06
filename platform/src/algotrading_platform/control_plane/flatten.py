"""Closing open positions for a crashed runner via direct RPyC to MT5."""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def flatten_positions(account) -> int:
    """Connects to MT5, closes all open positions. Returns the number closed.

    MT5/RPyC imports are lazy — Wine is not needed on a dev machine.
    """
    try:
        from algotrading_platform.adapters.mt5.client import RemoteMT5Client
    except Exception as e:
        log.error("MT5 client unavailable: %s", e)
        return 0

    client = RemoteMT5Client(host=account.terminal_host, port=account.terminal_port)
    try:
        if not client.api.initialize(
            login=int(account.login),
            password=account.password,
            server=account.server or "",
        ):
            log.warning("MT5 initialize failed: %s", client.api.last_error())
            return 0
        positions = client.get_positions() or []
        closed = 0
        for pos in positions:
            tick = client.get_tick(pos.symbol)
            try:
                from MetaTrader5 import (
                    ORDER_FILLING_IOC,
                    ORDER_TIME_GTC,
                    ORDER_TYPE_BUY,
                    ORDER_TYPE_SELL,
                    TRADE_ACTION_DEAL,
                )
            except Exception:
                log.error("MetaTrader5 module missing — cannot build close request")
                break

            order_type = ORDER_TYPE_SELL if pos.type == 0 else ORDER_TYPE_BUY
            price = tick.bid if order_type == ORDER_TYPE_SELL else tick.ask
            req = {
                "action": TRADE_ACTION_DEAL,
                "symbol": pos.symbol,
                "volume": pos.volume,
                "type": order_type,
                "position": pos.ticket,
                "price": price,
                "deviation": 20,
                "type_time": ORDER_TIME_GTC,
                "type_filling": ORDER_FILLING_IOC,
            }
            result = client.place_order(req)
            if result and getattr(result, "retcode", None) == 10009:
                closed += 1
        return closed
    finally:
        try:
            client.close()
        except Exception:
            pass
