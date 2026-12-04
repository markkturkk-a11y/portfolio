"""Average Directional Index, period 14 (Wilder, causal).

Trend-strength magnitude (non-directional), 0..100. Hypothesis: a context
feature — how *trendy* the market is now — in the spirit of atr_ratio but built
from directional movement rather than range. Wilder smoothing approximated by
ewm(alpha=1/14, adjust=False), which is causal and truncation-stable.
"""
import numpy as np
import pandas as pd

META = {"name": "adx_14", "kind": "continuous", "warmup": 28,
        "seed": None, "author": "mark"}

_P = 14


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    up = high.diff()
    down = -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)

    prev_close = close.shift(1)
    tr = pd.concat([(high - low),
                    (high - prev_close).abs(),
                    (low - prev_close).abs()], axis=1).max(axis=1)

    atr = tr.ewm(alpha=1 / _P, adjust=False).mean()
    atr = atr.where(atr > 0, np.nan)
    plus_di = 100 * plus_dm.ewm(alpha=1 / _P, adjust=False).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=1 / _P, adjust=False).mean() / atr

    di_sum = (plus_di + minus_di).where(lambda x: x > 0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / di_sum
    return dx.ewm(alpha=1 / _P, adjust=False).mean()
