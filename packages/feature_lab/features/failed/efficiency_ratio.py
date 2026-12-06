"""Kaufman efficiency ratio over 10 bars (causal).

Net displacement / total path length, in [0, 1]: 1 = clean trend, ~0 = chop.
Hypothesis: a regime/context measure of trend *quality* — something the vol-based
context features (atr_ratio) don't capture. Direction-agnostic by construction.
"""
import numpy as np
import pandas as pd

META = {"name": "efficiency_ratio", "kind": "continuous", "warmup": 11,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    change = (df["close"] - df["close"].shift(10)).abs()
    path = df["close"].diff().abs().rolling(10).sum()
    path = path.where(path > 0, np.nan)  # dead-flat window -> NaN, never inf
    return change / path
