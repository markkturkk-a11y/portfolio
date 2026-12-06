from __future__ import annotations

from datetime import UTC, datetime

import pytest

from algotrading_platform.strategies.filters import (
    TrailingStop,
    in_session,
    passes_volatility_filter,
)


def test_in_session_london():
    ts = datetime(2024, 6, 1, 9, 0, tzinfo=UTC)
    assert in_session(ts, "london") is True
    ts2 = datetime(2024, 6, 1, 22, 0, tzinfo=UTC)
    assert in_session(ts2, "london") is False


def test_in_session_unknown():
    with pytest.raises(ValueError):
        in_session(datetime.now(UTC), "moscow")


def test_volatility_filter():
    assert passes_volatility_filter(0.0010, min_atr=0.0005, max_atr=0.0020)
    assert not passes_volatility_filter(0.0001, min_atr=0.0005, max_atr=0.0020)


def test_trailing_buy():
    ts = TrailingStop(side="buy", initial_stop=1.0820, trail_pips=10, pip_size=0.0001)
    assert ts.update(1.0830) == pytest.approx(1.0820)  # 1.0820 still tighter than 1.0820
    assert ts.update(1.0850) == pytest.approx(1.0840)
    # never moves down
    assert ts.update(1.0830) == pytest.approx(1.0840)


def test_trailing_sell():
    ts = TrailingStop(side="sell", initial_stop=1.0900, trail_pips=10, pip_size=0.0001)
    assert ts.update(1.0890) == pytest.approx(1.0900)  # equal, no move
    assert ts.update(1.0860) == pytest.approx(1.0870)
    assert ts.update(1.0890) == pytest.approx(1.0870)
