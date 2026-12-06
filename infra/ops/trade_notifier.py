"""Public entry points the trading bots call to post open/close trade
notifications to Telegram. Every call is wrapped so a notification failure
never interrupts the trading loop.
"""
from __future__ import annotations

import traceback
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import MetaTrader5 as mt5

import account_config
import chart_renderer
import formatting
import state_store
import telegram_client

ERROR_LOG = Path(__file__).parent / "logs" / "trade_notifier.log"


def _log_error(msg: str) -> None:
    # Best-effort only: this is called from the except blocks below, so if
    # logging itself fails (disk full, permissions, logs/ unwritable) we
    # must swallow that too rather than let it propagate into the trading
    # loop we're trying to protect.
    try:
        ERROR_LOG.parent.mkdir(exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _get_candles(symbol: str, count: int = 100) -> pd.DataFrame:
    rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 0, count)
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df.rename(columns={"tick_volume": "volume"}, inplace=True)
    return df


def notify_trade_opened(
    symbol: str,
    direction: str,
    lot: float,
    entry_price: float,
    sl_price: float,
    tp_price: float,
    strategy_name: str,
    ticket: int,
) -> None:
    try:
        _notify_trade_opened_impl(
            symbol, direction, lot, entry_price, sl_price, tp_price, strategy_name, ticket
        )
    except Exception:
        _log_error(f"notify_trade_opened failed for ticket={ticket}: {traceback.format_exc()}")


def _notify_trade_opened_impl(symbol, direction, lot, entry_price, sl_price, tp_price, strategy_name, ticket):
    account = mt5.account_info()
    symbol_info = mt5.symbol_info(symbol)
    digits = symbol_info.digits

    # symbol_info.trade_tick_value is unreliable on some accounts/brokers
    # (verified off by 10x on this demo account vs real position PnL) --
    # order_calc_profit asks the broker's own pricing engine directly and
    # handles BUY/SELL sign automatically.
    order_type = mt5.ORDER_TYPE_BUY if direction.upper() == "BUY" else mt5.ORDER_TYPE_SELL
    sl_dollars = mt5.order_calc_profit(order_type, symbol, lot, entry_price, sl_price)
    tp_dollars = mt5.order_calc_profit(order_type, symbol, lot, entry_price, tp_price)
    if sl_dollars is None or tp_dollars is None:
        _log_error(f"notify_trade_opened: order_calc_profit failed for ticket={ticket}: {mt5.last_error()}")
        return

    caption = formatting.format_open_caption(
        strategy_name=strategy_name,
        account_label=account_config.get_account_label(account.login),
        symbol=symbol, direction=direction, lot=lot,
        entry=entry_price, sl=sl_price, tp=tp_price,
        sl_dollars=sl_dollars, tp_dollars=tp_dollars, digits=digits,
    )
    candles = _get_candles(symbol)
    chart_png = chart_renderer.render_chart(candles, entry=entry_price, sl=sl_price, tp=tp_price, digits=digits)
    message_id = telegram_client.send_photo(chart_png, caption)
    state_store.set_open_trade(account.login, ticket, message_id, chat_id=0)


def notify_trade_closed(
    symbol: str,
    ticket: int,
    strategy_name: str,
    entry_price: float,
    sl_price: float,
    tp_price: float,
) -> None:
    try:
        _notify_trade_closed_impl(symbol, ticket, strategy_name, entry_price, sl_price, tp_price)
    except Exception:
        _log_error(f"notify_trade_closed failed for ticket={ticket}: {traceback.format_exc()}")


def _notify_trade_closed_impl(symbol, ticket, strategy_name, entry_price, sl_price, tp_price):
    account = mt5.account_info()
    symbol_info = mt5.symbol_info(symbol)
    digits = symbol_info.digits

    deals = mt5.history_deals_get(position=ticket) or []
    close_deal = next((d for d in deals if d.entry == mt5.DEAL_ENTRY_OUT), None)
    if close_deal is None:
        _log_error(f"notify_trade_closed: no closing deal found for ticket={ticket}")
        return

    reason_map = {mt5.DEAL_REASON_SL: "SL", mt5.DEAL_REASON_TP: "TP"}
    reason = reason_map.get(close_deal.reason, "External")
    trade_pnl = close_deal.profit + close_deal.swap + close_deal.commission
    exit_price = close_deal.price

    running_pnl = state_store.add_realized_pnl(account.login, trade_pnl)
    open_trade = state_store.pop_open_trade(account.login, ticket)
    reply_to = open_trade["message_id"] if open_trade else None

    candles = _get_candles(symbol)
    chart_png = chart_renderer.render_chart(
        candles, entry=entry_price, sl=sl_price, tp=tp_price, digits=digits,
        exit_price=exit_price,
    )
    caption = formatting.format_close_caption(
        reason=reason, symbol=symbol, trade_pnl=trade_pnl, exit_price=exit_price,
        digits=digits, balance=account.balance, running_pnl=running_pnl,
    )
    telegram_client.send_photo(chart_png, caption, reply_to_message_id=reply_to)
