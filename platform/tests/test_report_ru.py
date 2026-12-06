"""Tests for the Russian-language Markdown report."""

from __future__ import annotations

from datetime import UTC, datetime

from algotrading_platform.reporting.report_ru import render_report_md


def _cfg():
    return {
        "strategy": {"name": "examples.strategies.rsi_reversal:RSIReversal", "git_sha": "abc123"},
        "data": {"symbol": "EUR/USD", "timeframes": ["H1"], "start": "2024-01-15", "end": "2024-03-31"},
        "venue": {"leverage": 10, "starting_balance": 10000.0,
                  "fill_model": {"prob_slippage": 0.3}, "spread_markup_pips": 0.2},
        "ml": {"enabled": False},
        "params": {"rsi_period": 14},
    }


def test_report_contains_russian_headers():
    md = render_report_md(
        run_id="abc-1234",
        cfg=_cfg(),
        metrics={
            "sharpe": 0.5,
            "ending_balance": 10500.0,
            "trade_stats": {"total_trades": 100, "won": 40, "lost": 60, "win_rate": 0.4,
                            "avg_win": 100.0, "avg_loss": -50.0, "best_trade": 400.0,
                            "worst_trade": -200.0, "profit_factor": 1.234,
                            "win_streak_max": 4, "loss_streak_max": 6, "expectancy": 5.0},
            "max_drawdown_pct": 9.87,
            "warmup_info": {"mode": "auto", "requested_bars": 50, "largest_tf": "H1",
                            "warmup_window_seconds": 50 * 3600,
                            "effective_start": "2024-01-13T00:00:00+00:00",
                            "nominal_start": "2024-01-15T00:00:00+00:00"},
        },
        started_at=datetime(2026, 4, 30, tzinfo=UTC),
        hypothesis="Synthetic example hypothesis",
    )
    # Sanity: the main Russian headings are present
    assert "Отчёт по бэктесту" in md
    assert "## Сводка" in md
    assert "## Статистика по сделкам" in md
    assert "## Прогрев индикаторов" in md
    assert "## Гипотеза" in md

    # The numbers made it into the report
    assert "100" in md         # total_trades
    assert "0.500" in md       # sharpe (.3f)
    assert "9.87%" in md       # max_drawdown_pct
    assert "1.234" in md       # profit_factor
    assert "auto" in md        # warmup mode


def test_report_handles_missing_fields():
    md = render_report_md(
        run_id="x",
        cfg={"strategy": {"name": "x"}, "data": {"symbol": "EURUSD", "timeframes": []}, "venue": {}, "ml": {}, "params": {}},
        metrics={},
    )
    # Must not crash on empty metrics
    assert "Отчёт по бэктесту" in md
    assert "—" in md  # dashes stand in for missing values


def test_report_with_forecast_accuracy():
    md = render_report_md(
        run_id="ml-1",
        cfg=_cfg(),
        metrics={
            "forecast_accuracy": {
                "mae": 0.0023, "rmse": 0.0031, "directional_accuracy": 0.62,
                "band_coverage": 0.81, "n_windows": 100,
            },
        },
    )
    assert "Качество прогноза модели" in md
    assert "Directional accuracy" in md
    assert "62.00%" in md
