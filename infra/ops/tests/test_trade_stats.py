from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pandas as pd

import trade_stats


def _deal(position_id, magic, symbol, type_, entry, time_dt, profit=0.0, swap=0.0, commission=0.0, volume=0.1):
    return {
        "position_id": position_id, "magic": magic, "symbol": symbol,
        "type": type_, "entry": entry,
        "time": int(time_dt.timestamp()),
        "profit": profit, "swap": swap, "commission": commission, "volume": volume,
    }


def test_reconstruct_trades_pairs_open_and_close():
    t0 = datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc)
    deals = pd.DataFrame([
        _deal(1, 234002, "XAUUSD", 0, 0, t0, commission=-0.5),
        _deal(1, 234002, "XAUUSD", 1, 1, t1, profit=10.0, swap=-0.2),
    ])

    trades = trade_stats.reconstruct_trades(deals)

    assert len(trades) == 1
    row = trades.iloc[0]
    assert row["position_id"] == 1
    assert row["magic"] == 234002
    assert row["symbol"] == "XAUUSD"
    assert row["direction"] == "Long"
    assert row["open_time"] == t0
    assert row["close_time"] == t1
    assert row["hold_seconds"] == 7200.0
    assert round(row["profit"], 2) == 10.0 - 0.2 - 0.5
    assert row["volume"] == 0.1


def test_reconstruct_trades_skips_still_open_position():
    t0 = datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc)
    deals = pd.DataFrame([_deal(2, 234002, "XAUUSD", 0, 0, t0)])

    trades = trade_stats.reconstruct_trades(deals)

    assert len(trades) == 0


def test_reconstruct_trades_separates_by_position_id():
    t0 = datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 7, 20, 11, 0, tzinfo=timezone.utc)
    deals = pd.DataFrame([
        _deal(1, 234002, "XAUUSD", 0, 0, t0),
        _deal(1, 234002, "XAUUSD", 1, 1, t1, profit=5.0),
        _deal(2, 234004, "EURUSD", 1, 0, t0),
        _deal(2, 234004, "EURUSD", 0, 1, t1, profit=-3.0),
    ])

    trades = trade_stats.reconstruct_trades(deals)

    assert len(trades) == 2
    assert set(trades["position_id"]) == {1, 2}
    short_trade = trades[trades["position_id"] == 2].iloc[0]
    assert short_trade["direction"] == "Short"


def test_reconstruct_trades_empty_input_returns_empty_dataframe_with_columns():
    trades = trade_stats.reconstruct_trades(pd.DataFrame())
    assert len(trades) == 0
    assert list(trades.columns) == [
        "position_id", "magic", "symbol", "direction",
        "open_time", "close_time", "hold_seconds", "profit", "volume",
    ]


def _trade(profit, direction="Long", close_time=None, open_time=None, hold_seconds=3600.0):
    close_time = close_time or datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc)
    open_time = open_time or (close_time - timedelta(seconds=hold_seconds))
    return {
        "profit": profit, "direction": direction,
        "open_time": open_time, "close_time": close_time,
        "hold_seconds": hold_seconds,
    }


def test_compute_metrics_empty_trades_returns_zeroed_defaults():
    metrics = trade_stats.compute_metrics(pd.DataFrame(columns=[
        "profit", "direction", "open_time", "close_time", "hold_seconds",
    ]))
    assert metrics["trade_count"] == 0
    assert metrics["total_pnl"] == 0.0
    assert metrics["win_rate"] == 0.0
    assert metrics["sharpe"] is None
    assert metrics["calmar"] is None


def test_compute_metrics_basic_stats():
    base = datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc)
    trades = pd.DataFrame([
        _trade(100.0, "Long", close_time=base + timedelta(hours=1)),
        _trade(-50.0, "Short", close_time=base + timedelta(hours=2)),
        _trade(30.0, "Long", close_time=base + timedelta(hours=3)),
    ])

    metrics = trade_stats.compute_metrics(trades)

    assert metrics["trade_count"] == 3
    assert metrics["total_pnl"] == 80.0
    assert metrics["wins"] == 2
    assert metrics["losses"] == 1
    assert round(metrics["win_rate"], 2) == round(200 / 3, 2)
    assert metrics["longs"] == 2
    assert metrics["shorts"] == 1


def test_compute_metrics_max_drawdown_is_largest_peak_to_trough_decline():
    base = datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc)
    trades = pd.DataFrame([
        _trade(100.0, close_time=base + timedelta(hours=1)),
        _trade(-40.0, close_time=base + timedelta(hours=2)),
        _trade(30.0, close_time=base + timedelta(hours=3)),
    ])

    metrics = trade_stats.compute_metrics(trades)

    assert metrics["max_drawdown"] == -40.0


def test_compute_metrics_streaks():
    base = datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc)
    profits = [10, 10, -5, -5, -5, 10]
    trades = pd.DataFrame([
        _trade(p, close_time=base + timedelta(hours=i + 1)) for i, p in enumerate(profits)
    ])

    metrics = trade_stats.compute_metrics(trades)

    assert metrics["win_streak"] == 2
    assert metrics["lose_streak"] == 3


def test_compute_metrics_avg_hold_seconds():
    base = datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc)
    trades = pd.DataFrame([
        _trade(10.0, close_time=base + timedelta(hours=1), hold_seconds=1800.0),
        _trade(10.0, close_time=base + timedelta(hours=2), hold_seconds=5400.0),
    ])

    metrics = trade_stats.compute_metrics(trades)

    assert metrics["avg_hold_seconds"] == 3600.0


def test_compute_metrics_sharpe_and_calmar_positive_for_profitable_streak():
    base = datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc)
    trades = pd.DataFrame([
        _trade(10.0, close_time=base + timedelta(hours=1)),
        _trade(20.0, close_time=base + timedelta(hours=2)),
        _trade(15.0, close_time=base + timedelta(hours=3)),
    ])

    metrics = trade_stats.compute_metrics(trades)

    assert metrics["sharpe"] is not None
    assert metrics["sharpe"] > 0
    assert metrics["calmar"] is not None
    assert metrics["calmar"] > 0


def test_compute_metrics_sharpe_negative_for_losing_streak():
    base = datetime(2026, 7, 20, 0, 0, tzinfo=timezone.utc)
    trades = pd.DataFrame([
        _trade(-10.0, close_time=base + timedelta(hours=1)),
        _trade(-20.0, close_time=base + timedelta(hours=2)),
        _trade(-15.0, close_time=base + timedelta(hours=3)),
    ])

    metrics = trade_stats.compute_metrics(trades)

    assert metrics["sharpe"] is not None
    assert metrics["sharpe"] < 0


def _position(symbol, type_, price_open, price_current, profit, opened_at, volume=0.1):
    return SimpleNamespace(
        symbol=symbol, type=type_, price_open=price_open, price_current=price_current,
        profit=profit, time=int(opened_at.timestamp()), volume=volume,
    )


def test_format_open_positions_empty():
    result = trade_stats.format_open_positions([], digits_lookup={})
    assert result == "Open positions (0):\n(none)"


def test_format_open_positions_lists_each_position():
    opened = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)
    positions = [_position("XAUUSD", 0, 2400.00, 2410.00, 1000.0, opened, volume=1.0)]

    result = trade_stats.format_open_positions(positions, digits_lookup={"XAUUSD": 2})

    assert result == (
        "Open positions (1):\n"
        "XAUUSD BUY 1.00 | Entry: 2400.00 -> 2410.00 | Floating: +1,000$ | Opened: 2026-01-05 08:00"
    )


def test_format_open_positions_multiple_and_sell_side():
    opened1 = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)
    opened2 = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)
    positions = [
        _position("XAUUSD", 0, 2400.00, 2410.00, 1000.0, opened1, volume=1.0),
        _position("EURUSD", 1, 1.10000, 1.09980, 10.0, opened2, volume=0.5),
    ]

    result = trade_stats.format_open_positions(positions, digits_lookup={"XAUUSD": 2, "EURUSD": 5})

    assert result == (
        "Open positions (2):\n"
        "XAUUSD BUY 1.00 | Entry: 2400.00 -> 2410.00 | Floating: +1,000$ | Opened: 2026-01-05 08:00\n"
        "EURUSD SELL 0.50 | Entry: 1.10000 -> 1.09980 | Floating: +10$ | Opened: 2026-01-05 18:00"
    )


def test_format_trade_line():
    trade = pd.Series({
        "close_time": datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
        "symbol": "EURUSD", "direction": "Long", "volume": 0.50, "profit": -5.0,
    })
    assert trade_stats.format_trade_line(trade) == "2026-01-05 12:00 EURUSD LONG 0.50 -5$"


def test_format_strategy_section_combines_everything():
    positions = []
    trades_df = pd.DataFrame([{
        "close_time": datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
        "symbol": "EURUSD", "direction": "Long", "volume": 0.50, "profit": -5.0,
    }])
    metrics = {
        "total_pnl": -5.0, "win_rate": 0.0, "wins": 0, "losses": 1,
        "max_drawdown": -5.0, "sharpe": 1.23, "calmar": 4.56,
        "win_streak": 0, "lose_streak": 1, "longs": 1, "shorts": 0,
        "avg_hold_seconds": 3600.0,
    }

    result = trade_stats.format_strategy_section(
        "Rules", "MetaQuotes-Demo", positions, trades_df, metrics, digits_lookup={"EURUSD": 5},
    )

    assert result == (
        "[Rules | Acc: MetaQuotes-Demo]\n"
        "Open positions (0):\n"
        "(none)\n"
        "\n"
        "Trades (1):\n"
        "2026-01-05 12:00 EURUSD LONG 0.50 -5$\n"
        "\n"
        "Metrics (closed trades):\n"
        "Total PnL: -5$\n"
        "Win rate: 0.0% (0W/1L)\n"
        "Max Drawdown: -5$\n"
        "Sharpe: 1.23\n"
        "Calmar: 4.56\n"
        "Longest win streak: 0\n"
        "Longest lose streak: 1\n"
        "Long/Short: 1/0\n"
        "Avg time in position: 1:00:00"
    )


def test_format_strategy_section_zero_trades_shows_none():
    trades_df = pd.DataFrame(columns=["close_time", "symbol", "direction", "volume", "profit"])
    metrics = trade_stats.compute_metrics(trades_df)

    result = trade_stats.format_strategy_section(
        "XGB", "MetaQuotes-Demo", [], trades_df, metrics, digits_lookup={},
    )

    assert "Trades (0):\n(none)" in result


def test_format_full_report_joins_sections_with_header():
    generated_at = datetime(2026, 7, 22, 21, 0, tzinfo=timezone.utc)
    result = trade_stats.format_full_report(["SECTION_A", "SECTION_B"], generated_at)

    assert result == (
        "=== Hourly Stats Report ===\n"
        "Generated: 2026-07-22 21:00 UTC\n"
        "\n"
        "SECTION_A\n"
        "\n"
        "SECTION_B"
    )


def test_format_strategy_section_handles_infinite_calmar():
    """Test that infinite calmar (zero drawdown, positive PnL) renders as ∞ not 'inf'."""
    positions = []
    trades_df = pd.DataFrame([{
        "close_time": datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
        "symbol": "EURUSD", "direction": "Long", "volume": 0.50, "profit": 50.0,
    }])
    metrics = {
        "total_pnl": 50.0, "win_rate": 100.0, "wins": 1, "losses": 0,
        "max_drawdown": 0.0, "sharpe": 2.5, "calmar": float('inf'),
        "win_streak": 1, "lose_streak": 0, "longs": 1, "shorts": 0,
        "avg_hold_seconds": 3600.0,
    }

    result = trade_stats.format_strategy_section(
        "TestStrat", "Account-1", positions, trades_df, metrics, digits_lookup={"EURUSD": 5},
    )

    # Verify that the calmar line contains ∞ and not "inf"
    assert "Calmar: ∞" in result


def test_format_full_report_default_title_unchanged():
    generated_at = datetime(2026, 7, 22, 21, 0, tzinfo=timezone.utc)
    result = trade_stats.format_full_report(["SECTION_A"], generated_at)
    assert result.startswith("=== Hourly Stats Report ===\n")


def test_format_full_report_custom_title():
    generated_at = datetime(2026, 7, 22, 21, 0, tzinfo=timezone.utc)
    result = trade_stats.format_full_report(["SECTION_A"], generated_at, title="Open Positions Update")

    assert result == (
        "=== Open Positions Update ===\n"
        "Generated: 2026-07-22 21:00 UTC\n"
        "\n"
        "SECTION_A"
    )


def test_format_strategy_positions_only_empty():
    result = trade_stats.format_strategy_positions_only("Rules", "MetaQuotes-Demo", [], digits_lookup={})

    assert result == (
        "[Rules | Acc: MetaQuotes-Demo]\n"
        "Open positions (0):\n"
        "(none)"
    )


def test_format_strategy_positions_only_with_positions():
    opened = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)
    positions = [_position("XAUUSD", 0, 2400.00, 2410.00, 1000.0, opened, volume=1.0)]

    result = trade_stats.format_strategy_positions_only(
        "Chronos", "MetaQuotes-Demo", positions, digits_lookup={"XAUUSD": 2},
    )

    assert result == (
        "[Chronos | Acc: MetaQuotes-Demo]\n"
        "Open positions (1):\n"
        "XAUUSD BUY 1.00 | Entry: 2400.00 -> 2410.00 | Floating: +1,000$ | Opened: 2026-01-05 08:00"
    )
    assert "Calmar: inf" not in result
