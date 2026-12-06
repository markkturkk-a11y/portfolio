"""Pure trade-history reconstruction, performance-metrics computation, and
report formatting for the hourly stats reporter. No MT5 calls here --
callers fetch deals/positions via the MetaTrader5 package and pass the
results in.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pandas as pd

import formatting

DEAL_ENTRY_IN = 0
DEAL_ENTRY_OUT = 1
DEAL_TYPE_BUY = 0

_TRADE_COLUMNS = [
    "position_id", "magic", "symbol", "direction",
    "open_time", "close_time", "hold_seconds", "profit", "volume",
]


def reconstruct_trades(deals_df: pd.DataFrame) -> pd.DataFrame:
    """Pair each position's opening deal with its closing deal via
    position_id, returning one row per completed round-trip trade.
    Positions with no closing deal yet (still open) are skipped.
    """
    empty_result = pd.DataFrame(columns=_TRADE_COLUMNS)
    if len(deals_df) == 0:
        return empty_result

    df = deals_df.copy()
    df["time_dt"] = pd.to_datetime(df["time"], unit="s", utc=True)

    trades = []
    for position_id, group in df.groupby("position_id"):
        group = group.sort_values("time_dt")
        opens = group[group["entry"] == DEAL_ENTRY_IN]
        closes = group[group["entry"] == DEAL_ENTRY_OUT]
        if len(opens) == 0 or len(closes) == 0:
            continue
        open_deal = opens.iloc[0]
        close_deal = closes.iloc[-1]
        total_profit = (
            closes["profit"].sum() + closes["swap"].sum()
            + closes["commission"].sum() + opens["commission"].sum()
        )
        trades.append({
            "position_id": position_id,
            "magic": open_deal["magic"],
            "symbol": open_deal["symbol"],
            "direction": "Long" if open_deal["type"] == DEAL_TYPE_BUY else "Short",
            "open_time": open_deal["time_dt"],
            "close_time": close_deal["time_dt"],
            "hold_seconds": (close_deal["time_dt"] - open_deal["time_dt"]).total_seconds(),
            "profit": total_profit,
            "volume": open_deal["volume"],
        })

    if not trades:
        return empty_result
    return pd.DataFrame(trades)


def compute_metrics(trades_df: pd.DataFrame) -> dict:
    """Compute performance metrics from a set of closed trades (as returned
    by reconstruct_trades). Returns zeroed/None-safe defaults when empty.
    """
    n = len(trades_df)
    if n == 0:
        return {
            "trade_count": 0, "total_pnl": 0.0, "win_rate": 0.0,
            "wins": 0, "losses": 0, "max_drawdown": 0.0,
            "sharpe": None, "calmar": None,
            "win_streak": 0, "lose_streak": 0,
            "longs": 0, "shorts": 0, "avg_hold_seconds": 0.0,
        }

    sub = trades_df.sort_values("close_time")
    profits = sub["profit"].to_numpy()
    total_pnl = float(profits.sum())
    wins = int((sub["profit"] > 0).sum())
    losses = n - wins
    win_rate = 100.0 * wins / n

    cum = sub["profit"].cumsum()
    running_max = cum.cummax()
    max_drawdown = float((cum - running_max).min())

    span_days = max(
        (sub["close_time"].max() - sub["open_time"].min()).total_seconds() / 86400.0, 1e-9
    )
    years = span_days / 365.0
    annualized_pnl = total_pnl / years if years > 0 else float("nan")

    mean_ret = profits.mean()
    std_ret = profits.std(ddof=1) if n > 1 else float("nan")
    trades_per_year = n / years if years > 0 else float("nan")
    sharpe = (
        (mean_ret / std_ret) * math.sqrt(trades_per_year)
        if std_ret and not math.isnan(std_ret) and std_ret != 0
        else None
    )

    calmar = (
        (annualized_pnl / abs(max_drawdown)) if max_drawdown < 0
        else (float('inf') if total_pnl > 0 else None)
    )

    win_streak = lose_streak = cur_win = cur_lose = 0
    for is_win in (sub["profit"] > 0):
        if is_win:
            cur_win += 1
            cur_lose = 0
        else:
            cur_lose += 1
            cur_win = 0
        win_streak = max(win_streak, cur_win)
        lose_streak = max(lose_streak, cur_lose)

    longs = int((sub["direction"] == "Long").sum())
    shorts = int((sub["direction"] == "Short").sum())
    avg_hold_seconds = float(sub["hold_seconds"].mean())

    return {
        "trade_count": n, "total_pnl": total_pnl, "win_rate": win_rate,
        "wins": wins, "losses": losses, "max_drawdown": max_drawdown,
        "sharpe": sharpe, "calmar": calmar,
        "win_streak": win_streak, "lose_streak": lose_streak,
        "longs": longs, "shorts": shorts, "avg_hold_seconds": avg_hold_seconds,
    }


def format_open_positions(positions: list, digits_lookup: dict[str, int]) -> str:
    if not positions:
        return "Open positions (0):\n(none)"

    lines = [f"Open positions ({len(positions)}):"]
    for p in positions:
        side = "BUY" if p.type == 0 else "SELL"
        digits = digits_lookup.get(p.symbol, 2)
        opened = datetime.fromtimestamp(p.time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        lines.append(
            f"{p.symbol} {side} {p.volume:.2f} "
            f"| Entry: {formatting.format_price(p.price_open, digits)} -> {formatting.format_price(p.price_current, digits)} "
            f"| Floating: {formatting.format_dollars(p.profit)} | Opened: {opened}"
        )
    return "\n".join(lines)


def format_trade_line(trade: pd.Series) -> str:
    date_str = trade["close_time"].strftime("%Y-%m-%d %H:%M")
    direction = trade["direction"].upper()
    return f"{date_str} {trade['symbol']} {direction} {trade['volume']:.2f} {formatting.format_dollars(trade['profit'])}"


def format_strategy_section(
    strategy_name: str,
    account_label: str,
    positions: list,
    trades_df: pd.DataFrame,
    metrics: dict,
    digits_lookup: dict[str, int],
) -> str:
    lines = [f"[{strategy_name} | Acc: {account_label}]"]
    lines.append(format_open_positions(positions, digits_lookup))
    lines.append("")

    n = len(trades_df)
    lines.append(f"Trades ({n}):")
    if n == 0:
        lines.append("(none)")
    else:
        for _, trade in trades_df.sort_values("close_time").iterrows():
            lines.append(format_trade_line(trade))
    lines.append("")

    lines.append("Metrics (closed trades):")
    lines.append(f"Total PnL: {formatting.format_dollars(metrics['total_pnl'])}")
    lines.append(f"Win rate: {metrics['win_rate']:.1f}% ({metrics['wins']}W/{metrics['losses']}L)")
    lines.append(f"Max Drawdown: {formatting.format_dollars(metrics['max_drawdown'])}")

    # Handle sharpe with infinity check
    if metrics["sharpe"] is None:
        sharpe_str = "n/a"
    elif math.isinf(metrics["sharpe"]):
        sharpe_str = "∞"
    else:
        sharpe_str = f"{metrics['sharpe']:.2f}"

    # Handle calmar with infinity check
    if metrics["calmar"] is None:
        calmar_str = "n/a"
    elif math.isinf(metrics["calmar"]):
        calmar_str = "∞"
    else:
        calmar_str = f"{metrics['calmar']:.2f}"

    lines.append(f"Sharpe: {sharpe_str}")
    lines.append(f"Calmar: {calmar_str}")
    lines.append(f"Longest win streak: {metrics['win_streak']}")
    lines.append(f"Longest lose streak: {metrics['lose_streak']}")
    lines.append(f"Long/Short: {metrics['longs']}/{metrics['shorts']}")
    avg_hold = str(timedelta(seconds=int(metrics["avg_hold_seconds"])))
    lines.append(f"Avg time in position: {avg_hold}")

    return "\n".join(lines)


def format_strategy_positions_only(
    strategy_name: str,
    account_label: str,
    positions: list,
    digits_lookup: dict[str, int],
) -> str:
    """Lightweight section for the frequent small report: just the current
    open positions for one strategy, no trade history or metrics."""
    lines = [f"[{strategy_name} | Acc: {account_label}]"]
    lines.append(format_open_positions(positions, digits_lookup))
    return "\n".join(lines)


def format_full_report(sections: list[str], generated_at: datetime, title: str = "Hourly Stats Report") -> str:
    header = f"=== {title} ===\nGenerated: {generated_at.strftime('%Y-%m-%d %H:%M')} UTC"
    return "\n\n".join([header] + sections)
