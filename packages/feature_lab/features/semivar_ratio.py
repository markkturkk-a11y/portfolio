"""Downside/upside semideviation ratio over 20 bars (causal).

Hypothesis: the balance of downside vs. upside realized volatility captures
return asymmetry that symmetric vol (std / ATR) misses. >1 = downside-dominated
window. Orthogonal to the vol *level* (which is already dead for direction).
"""
import numpy as np
import pandas as pd

META = {"name": "semivar_ratio", "kind": "continuous", "warmup": 21,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    r = df["close"].pct_change()
    down = r.where(r < 0, 0.0)
    up = r.where(r > 0, 0.0)
    down_dev = (down ** 2).rolling(20).mean() ** 0.5
    up_dev = (up ** 2).rolling(20).mean() ** 0.5
    up_dev = up_dev.where(up_dev > 0, np.nan)  # no up-moves in window -> NaN, never inf
    return down_dev / up_dev
