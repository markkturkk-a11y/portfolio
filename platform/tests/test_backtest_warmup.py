"""Unit tests for the warmup logic. No Nautilus / no DB."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from algotrading_platform.config.schema import DataConfig
from algotrading_platform.runners.warmup import (
    compute_warmup_plan,
    largest_timeframe,
    soft_degrade_against_catalog,
    timeframe_seconds,
)

# ===== timeframe helpers ==================================================

def test_timeframe_seconds_known():
    assert timeframe_seconds("M1") == 60
    assert timeframe_seconds("M5") == 300
    assert timeframe_seconds("H1") == 3600
    assert timeframe_seconds("H4") == 4 * 3600
    assert timeframe_seconds("D1") == 24 * 3600


def test_timeframe_seconds_unknown_raises():
    with pytest.raises(ValueError):
        timeframe_seconds("W1")


def test_largest_timeframe_picks_biggest():
    assert largest_timeframe(["M5"]) == "M5"
    assert largest_timeframe(["M5", "H1", "M15"]) == "H1"
    assert largest_timeframe(["H4", "D1", "M1"]) == "D1"


# ===== compute_warmup_plan =================================================

def _start():
    return datetime(2024, 4, 1, tzinfo=UTC)


def test_plan_disabled_when_none():
    plan = compute_warmup_plan(
        nominal_start=_start(), timeframes=["H4"], warmup_bars=None,
    )
    assert plan.mode == "disabled"
    assert plan.requested_bars == 0
    assert plan.warmup_window == timedelta(0)
    assert plan.effective_start == _start()


def test_plan_fixed_int():
    plan = compute_warmup_plan(
        nominal_start=_start(), timeframes=["H4"], warmup_bars=50,
    )
    assert plan.mode == "fixed"
    assert plan.requested_bars == 50
    assert plan.largest_tf == "H4"
    # 50 H4-bars × 4h = 200h
    assert plan.warmup_window == timedelta(hours=200)
    assert plan.effective_start == _start() - timedelta(hours=200)


def test_plan_uses_largest_timeframe():
    plan = compute_warmup_plan(
        nominal_start=_start(), timeframes=["M5", "H1", "H4"], warmup_bars=10,
    )
    # H4 picked → 10 × 4h = 40h
    assert plan.largest_tf == "H4"
    assert plan.warmup_window == timedelta(hours=40)


def test_plan_auto_calls_resolver():
    plan = compute_warmup_plan(
        nominal_start=_start(),
        timeframes=["H4"],
        warmup_bars="auto",
        auto_resolver=lambda: 28,
    )
    assert plan.mode == "auto"
    assert plan.requested_bars == 28
    assert plan.warmup_window == timedelta(hours=28 * 4)


def test_plan_auto_without_resolver_raises():
    with pytest.raises(RuntimeError):
        compute_warmup_plan(
            nominal_start=_start(), timeframes=["H4"], warmup_bars="auto",
        )


def test_plan_auto_resolver_returning_zero_is_disabled_window():
    plan = compute_warmup_plan(
        nominal_start=_start(),
        timeframes=["H4"],
        warmup_bars="auto",
        auto_resolver=lambda: 0,
    )
    assert plan.mode == "auto"
    assert plan.warmup_window == timedelta(0)
    assert plan.effective_start == _start()


def test_plan_normalizes_naive_datetime():
    naive = datetime(2024, 4, 1)
    plan = compute_warmup_plan(
        nominal_start=naive, timeframes=["H4"], warmup_bars=5,
    )
    assert plan.effective_start.tzinfo == UTC


# ===== soft-degradation =====================================================

def test_soft_degrade_full_warmup_available():
    plan = compute_warmup_plan(
        nominal_start=_start(), timeframes=["H4"], warmup_bars=10,
    )
    catalog_earliest = plan.effective_start - timedelta(days=30)
    new_plan = soft_degrade_against_catalog(plan, catalog_earliest=catalog_earliest)
    assert new_plan == plan  # unchanged


def test_soft_degrade_catalog_clipped_to_partial():
    plan = compute_warmup_plan(
        nominal_start=_start(), timeframes=["H4"], warmup_bars=100,  # 400h ago
    )
    # catalog has only 200h of pre-start data
    catalog_earliest = _start() - timedelta(hours=200)
    new_plan = soft_degrade_against_catalog(plan, catalog_earliest=catalog_earliest)
    assert new_plan.effective_start == catalog_earliest
    assert new_plan.warmup_window == timedelta(hours=200)
    assert new_plan.requested_bars == 100  # original request preserved
    assert new_plan.nominal_start == _start()


def test_soft_degrade_no_pre_start_data_falls_back_to_classic():
    plan = compute_warmup_plan(
        nominal_start=_start(), timeframes=["H4"], warmup_bars=50,
    )
    catalog_earliest = _start() + timedelta(hours=10)
    new_plan = soft_degrade_against_catalog(plan, catalog_earliest=catalog_earliest)
    assert new_plan.effective_start == _start()
    assert new_plan.warmup_window == timedelta(0)


def test_soft_degrade_empty_catalog_falls_back():
    plan = compute_warmup_plan(
        nominal_start=_start(), timeframes=["H4"], warmup_bars=50,
    )
    new_plan = soft_degrade_against_catalog(plan, catalog_earliest=None)
    assert new_plan.warmup_window == timedelta(0)
    assert new_plan.effective_start == _start()


# ===== schema validation ====================================================

def test_data_config_warmup_none_default():
    cfg = DataConfig(symbol="EURUSD")
    assert cfg.warmup_bars is None


def test_data_config_warmup_int():
    cfg = DataConfig(symbol="EURUSD", warmup_bars=50)
    assert cfg.warmup_bars == 50


def test_data_config_warmup_auto():
    cfg = DataConfig(symbol="EURUSD", warmup_bars="auto")
    assert cfg.warmup_bars == "auto"


def test_data_config_warmup_invalid_string():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DataConfig(symbol="EURUSD", warmup_bars="foo")


def test_data_config_warmup_negative_int():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DataConfig(symbol="EURUSD", warmup_bars=-1)
