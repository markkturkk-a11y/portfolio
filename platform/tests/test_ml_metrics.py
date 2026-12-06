"""Unit tests for the extended ML metrics (no Nautilus)."""

from __future__ import annotations

import pytest

from algotrading_platform.reporting.ml_metrics import (
    drawdown_stats,
    forecast_accuracy_from_records,
    trade_stats,
)

# ─── trade_stats ───────────────────────────────────────────────────────────

def test_trade_stats_empty():
    s = trade_stats([])
    assert s.total_trades == 0
    assert s.win_rate == 0.0
    assert s.profit_factor == 0.0
    assert s.win_streak_max == 0


def test_trade_stats_basic():
    pnls = [100.0, -50.0, 80.0, -20.0, 60.0]
    s = trade_stats(pnls)
    assert s.total_trades == 5
    assert s.won == 3
    assert s.lost == 2
    assert s.win_rate == pytest.approx(0.6)
    assert s.avg_win == pytest.approx(80.0)
    assert s.avg_loss == pytest.approx(-35.0)
    assert s.best_trade == 100.0
    assert s.worst_trade == -50.0
    # gross_win=240, gross_loss=70 → PF=3.428...
    assert s.profit_factor == pytest.approx(240 / 70)
    assert s.expectancy == pytest.approx(34.0)


def test_trade_stats_all_wins_inf_pf_clamped_to_zero():
    s = trade_stats([10.0, 20.0, 30.0])
    # gross_loss == 0 → PF would be inf, we report 0.0 to keep JSON-safe.
    assert s.profit_factor == 0.0
    assert s.win_rate == 1.0


def test_trade_stats_streaks():
    pnls = [10, 5, 3, -1, -2, 4, 6, -3, 8, 9, 10, 11]
    s = trade_stats(pnls)
    # win streak: 4 (last 4) — actually last 4 are 9, 10, 11 = 3, plus 8 = 4? let's count
    # 10,5,3 -> 3, -1,-2 -> reset, 4,6 -> 2, -3 -> reset, 8,9,10,11 -> 4
    assert s.win_streak_max == 4
    # loss streak: -1,-2 -> 2 then reset, -3 -> 1 → max 2
    assert s.loss_streak_max == 2


# ─── drawdown_stats ────────────────────────────────────────────────────────

def test_drawdown_stats_monotonic_growth():
    s = drawdown_stats([100, 110, 120, 130])
    assert s.max_drawdown_pct == 0.0
    assert s.avg_drawdown_pct == 0.0


def test_drawdown_stats_one_drop():
    # Peak at 120, drop to 90 → DD = 25%
    s = drawdown_stats([100, 110, 120, 90, 95, 130])
    assert s.max_drawdown_pct == pytest.approx(25.0)
    assert s.avg_drawdown_pct > 0


def test_drawdown_stats_empty():
    s = drawdown_stats([])
    assert s.max_drawdown_pct == 0.0
    assert s.avg_drawdown_pct == 0.0


# ─── forecast_accuracy ────────────────────────────────────────────────────

def test_forecast_accuracy_basic():
    records = [
        # pred=1.10, actual=1.105, ref=1.10 → err=−0.005, dir UP correct
        {"features": {"close": 1.10, "actual_close_h1": 1.105},
         "output": {"predicted_close": 1.10, "lower": 1.09, "upper": 1.12}},
        # pred=1.11, actual=1.108, ref=1.10 → err=+0.002, dir UP correct
        {"features": {"close": 1.10, "actual_close_h1": 1.108},
         "output": {"predicted_close": 1.11, "lower": 1.09, "upper": 1.12}},
        # pred=1.09, actual=1.095, ref=1.10 → err=−0.005, dir DOWN incorrect (actual > ref)
        {"features": {"close": 1.10, "actual_close_h1": 1.095},
         "output": {"predicted_close": 1.09}},
    ]
    fa = forecast_accuracy_from_records(records)
    assert fa is not None
    assert fa.n_windows == 3
    assert fa.mae > 0
    assert fa.rmse >= fa.mae
    # 2 of 3 directions correct (third has actual > ref)
    # First: pred 1.10 not > ref 1.10 nor < ref → False
    # Second: pred 1.11 > ref 1.10 and actual 1.108 > ref 1.10 → True
    # Third: pred 1.09 < ref 1.10 but actual 1.095 < ref 1.10 → True
    assert fa.directional_accuracy == pytest.approx(2 / 3)
    # Band coverage: only first two records have lower/upper.
    # First: actual 1.105 in [1.09, 1.12] → True
    # Second: actual 1.108 in [1.09, 1.12] → True
    assert fa.band_coverage == pytest.approx(1.0)


def test_forecast_accuracy_no_records():
    assert forecast_accuracy_from_records([]) is None


def test_forecast_accuracy_skips_incomplete():
    records = [
        {"features": {}, "output": {}},
        {"features": {"close": 1.0, "actual_close_h1": 1.05},
         "output": {"predicted_close": 1.04}},
    ]
    fa = forecast_accuracy_from_records(records)
    assert fa is not None
    assert fa.n_windows == 1
