"""Mirror of consecutive_new_high_count for new 20-bar-low closes.

Adapted from my_strategies/reverse_triangle.py:59,70.
"""
import numpy as np
import pandas as pd

META = {"name": "consecutive_new_low_count", "kind": "continuous", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    low, close = df["low"], df["close"]
    recent_low = low.shift(1).rolling(20).min()
    is_new_low = (close < recent_low).astype(int)
    grp = (is_new_low == 0).cumsum()
    out = is_new_low.groupby(grp).cumsum().astype("float64")
    out[recent_low.isna()] = np.nan
    return out
