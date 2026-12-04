"""Standalone process: posts a small (open-positions-only) Telegram report
every 2 hours, and a full report (open positions, full closed-trade
history, performance metrics) once every 24 hours at UTC midnight.
Runs forever, matching the existing bots' pattern.
"""
from __future__ import annotations

import signal
import sys
import time
from datetime import datetime, timezone, timedelta

import pandas as pd
import MetaTrader5 as mt5

import strategy_magics
import telegram_client
import trade_stats
from account_config import get_account_label

EARLY_DATE = datetime(2026, 1, 1, tzinfo=timezone.utc)
SYMBOLS = ["XAUUSD", "EURUSD", "XAGUSD"]

REPORT_INTERVAL_HOURS = 2       # how often a report goes out
FULL_REPORT_HOUR = 0            # UTC hour of day when the full report fires
                                 # instead of the small one (must be a
                                 # multiple of REPORT_INTERVAL_HOURS)

state = {"running": True}


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


def seconds_until_next_boundary(now: datetime, interval_hours: int = REPORT_INTERVAL_HOURS) -> float:
    """Seconds until the next wall-clock boundary that's a multiple of
    interval_hours (e.g. interval_hours=2 -> 00:00, 02:00, 04:00, ...).
    Always returns the NEXT boundary strictly in the future, even when
    `now` is already exactly on one."""
    aligned_hour = (now.hour // interval_hours + 1) * interval_hours
    if aligned_hour >= 24:
        next_boundary = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        next_boundary = now.replace(hour=aligned_hour, minute=0, second=0, microsecond=0)
    return (next_boundary - now).total_seconds()


def build_report() -> str:
    deals = mt5.history_deals_get(EARLY_DATE, datetime.now(timezone.utc) + timedelta(days=1))
    deals_df = pd.DataFrame([d._asdict() for d in deals]) if deals else pd.DataFrame()
    all_trades = trade_stats.reconstruct_trades(deals_df)

    all_positions = mt5.positions_get() or []
    account = mt5.account_info()
    account_label = get_account_label(account.login)
    digits_lookup = {}
    for symbol in SYMBOLS:
        info = mt5.symbol_info(symbol)
        if info is not None:
            digits_lookup[symbol] = info.digits

    sections = []
    for strategy_name, magics in strategy_magics.STRATEGY_MAGICS.items():
        strategy_trades = all_trades[all_trades["magic"].isin(magics)] if len(all_trades) else all_trades
        strategy_positions = [p for p in all_positions if p.magic in magics]
        metrics = trade_stats.compute_metrics(strategy_trades)
        section = trade_stats.format_strategy_section(
            strategy_name, account_label, strategy_positions, strategy_trades, metrics, digits_lookup,
        )
        sections.append(section)

    return trade_stats.format_full_report(sections, datetime.now(timezone.utc))


def build_small_report() -> str:
    all_positions = mt5.positions_get() or []
    account = mt5.account_info()
    account_label = get_account_label(account.login)
    digits_lookup = {}
    for symbol in SYMBOLS:
        info = mt5.symbol_info(symbol)
        if info is not None:
            digits_lookup[symbol] = info.digits

    sections = []
    for strategy_name, magics in strategy_magics.STRATEGY_MAGICS.items():
        strategy_positions = [p for p in all_positions if p.magic in magics]
        section = trade_stats.format_strategy_positions_only(
            strategy_name, account_label, strategy_positions, digits_lookup,
        )
        sections.append(section)

    return trade_stats.format_full_report(sections, datetime.now(timezone.utc), title="Open Positions Update")


def send_report(full: bool) -> None:
    report = build_report() if full else build_small_report()
    telegram_client.send_message(report)
    log(f"{'Full' if full else 'Small'} report sent")


def main():
    log("=== Hourly Stats Reporter Starting ===")
    if not mt5.initialize():
        log(f"MT5 init failed: {mt5.last_error()}")
        sys.exit(1)

    try:
        send_report(full=True)
    except Exception as e:
        log(f"Report failed: {e}")

    while state["running"]:
        wait = seconds_until_next_boundary(datetime.now(timezone.utc))
        log(f"Sleeping {wait:.0f}s until next report")
        time.sleep(wait)
        if not state["running"]:
            break
        try:
            is_full = datetime.now(timezone.utc).hour == FULL_REPORT_HOUR
            send_report(full=is_full)
        except Exception as e:
            log(f"Report failed: {e}")

    log("=== SHUTDOWN ===")
    mt5.shutdown()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, lambda *_: state.update({"running": False}))
    main()
