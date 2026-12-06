"""Pure-python helpers used by strategies. Kept Nautilus-free for easy testing."""

from __future__ import annotations

from datetime import UTC, datetime, time


def in_session(ts: datetime, session: str) -> bool:
    """Whether ``ts`` (UTC) falls inside a named FX session.

    Approximate UTC bounds:
      london: 07:00–16:00
      newyork: 12:00–21:00
      tokyo:  00:00–09:00
      london_ny_overlap: 12:00–16:00
    """
    t = ts.astimezone(UTC).time()
    bounds = {
        "london": (time(7), time(16)),
        "newyork": (time(12), time(21)),
        "tokyo": (time(0), time(9)),
        "london_ny_overlap": (time(12), time(16)),
    }
    if session not in bounds:
        raise ValueError(f"unknown session: {session}")
    a, b = bounds[session]
    return a <= t < b


def passes_volatility_filter(atr_value: float, *, min_atr: float, max_atr: float) -> bool:
    """ATR-based regime filter: trade only when volatility is in a sensible band."""
    return min_atr <= atr_value <= max_atr


class TrailingStop:
    """Side-aware trailing stop helper. The strategy owns the position and feeds
    new prices in; this class returns the latest stop price.

    Example::

        ts = TrailingStop(side='buy', initial_stop=1.0820, trail_pips=10, pip_size=0.0001)
        new_stop = ts.update(last_price=1.0850)   # 1.0840
    """

    def __init__(self, *, side: str, initial_stop: float, trail_pips: float, pip_size: float):
        if side not in {"buy", "sell"}:
            raise ValueError("side must be 'buy' or 'sell'")
        self.side = side
        self.stop = initial_stop
        self.trail = trail_pips * pip_size

    def update(self, last_price: float) -> float:
        if self.side == "buy":
            candidate = last_price - self.trail
            if candidate > self.stop:
                self.stop = candidate
        else:
            candidate = last_price + self.trail
            if candidate < self.stop:
                self.stop = candidate
        return self.stop
