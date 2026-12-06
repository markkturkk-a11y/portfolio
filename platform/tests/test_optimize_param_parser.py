from __future__ import annotations

from algotrading_platform.runners.optimize import _parse_param


def test_int_range():
    assert _parse_param("rsi_period:5-30") == ("rsi_period", "int", 5, 30)


def test_float_range():
    assert _parse_param("oversold:20.5-40.5") == ("oversold", "float", 20.5, 40.5)
