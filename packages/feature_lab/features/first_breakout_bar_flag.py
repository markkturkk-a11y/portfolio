"""Binary marking only the FIRST bar of a 20-bar breakout (vs. continued extension)
-- the reversion-entry trigger bar. Adapted from my_strategies/reverse_triangle.py:
55-56, 67-72 (one-trade-per-level gate implies only the triggering bar matters).
"""
import numpy as np
import pandas as pd

META = {"name": "first_breakout_bar_flag", "kind": "binary", "warmup": 22, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    recent_high = high.shift(1).rolling(20).max()
    recent_low = low.shift(1).rolling(20).min()
    up_now = close > recent_high
    down_now = close < recent_low
    up_prev = up_now.shift(1).fillna(False)
    down_prev = down_now.shift(1).fillna(False)
    flag = ((up_now & ~up_prev) | (down_now & ~down_prev)).astype("float64")
    flag[recent_high.isna()] = np.nan
    return flag
