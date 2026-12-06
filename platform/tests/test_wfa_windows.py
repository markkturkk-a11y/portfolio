from __future__ import annotations

from datetime import date

from algotrading_platform.runners.wfa import _build_windows


def test_windows_basic():
    ws = _build_windows(date(2023, 1, 1), date(2024, 6, 30), train_months=6, test_months=2, step_months=2)
    assert ws[0].train_start == date(2023, 1, 1)
    assert ws[0].train_end == date(2023, 6, 30)
    assert ws[0].test_start == date(2023, 7, 1)
    # next window starts 2 months later
    assert ws[1].train_start == date(2023, 3, 1)


def test_windows_empty_when_too_short():
    ws = _build_windows(date(2024, 1, 1), date(2024, 2, 28), train_months=6, test_months=2, step_months=2)
    assert ws == []
