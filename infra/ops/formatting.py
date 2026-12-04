"""Pure formatting/conversion helpers for trade notification messages."""
from __future__ import annotations


def format_price(price: float, digits: int) -> str:
    return f"{price:.{digits}f}"


def format_dollars(amount: float) -> str:
    sign = "+" if amount >= 0 else ""
    return f"{sign}{amount:,.0f}$"


def format_balance(balance: float) -> str:
    return f"{balance:,.0f}"


def format_open_caption(
    strategy_name: str,
    account_label: str,
    symbol: str,
    direction: str,
    lot: float,
    entry: float,
    sl: float,
    tp: float,
    sl_dollars: float,
    tp_dollars: float,
    digits: int,
) -> str:
    return (
        f"[{strategy_name} | Acc: {account_label}]\n"
        f"{symbol} {direction.upper()} {lot:.2f}\n"
        f"Entry: {format_price(entry, digits)}\n"
        f"TP: {format_price(tp, digits)} ({format_dollars(tp_dollars)})\n"
        f"SL: {format_price(sl, digits)} ({format_dollars(sl_dollars)})"
    )


def format_close_caption(
    reason: str,
    symbol: str,
    trade_pnl: float,
    exit_price: float,
    digits: int,
    balance: float,
    running_pnl: float,
) -> str:
    return (
        f"Result: {reason}\n"
        f"{symbol} --> {format_dollars(trade_pnl)}\n"
        f"Exit: {format_price(exit_price, digits)}\n"
        f"Balance: {format_balance(balance)}\n"
        f"Account PnL: {format_dollars(running_pnl)}"
    )
