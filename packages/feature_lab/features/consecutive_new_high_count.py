"""Running count of consecutive bars making a new 20-bar-high close (breakout
persistence/exhaustion). Distinct from run_length (return-sign streak) -- this
counts consecutive new-extreme closes specifically.
Adapted from my_strategies/reverse_triangle.py:58,67.
"""
import numpy as np
import pandas as pd

META = {"name": "consecutive_new_high_count", "kind": "continuous", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, close = df["high"], df["close"]
    recent_high = high.shift(1).rolling(20).max()
    is_new_high = (close > recent_high).astype(int)
    grp = (is_new_high == 0).cumsum()
    out = is_new_high.groupby(grp).cumsum().astype("float64")
    out[recent_high.isna()] = np.nan
    return out
