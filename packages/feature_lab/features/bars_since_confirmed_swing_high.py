"""Bars elapsed since the last confirmed fractal swing high (window=3), causal.

Companion recency counter to dist_to_confirmed_swing_high_pips.
"""
import numpy as np
import pandas as pd

META = {"name": "bars_since_confirmed_swing_high", "kind": "continuous", "warmup": 20, "seed": None}

W = 3


def compute(df: pd.DataFrame) -> pd.Series:
    high = df["high"]
    left_max = pd.concat([high.shift(k) for k in range(1, W + 1)], axis=1).max(axis=1)
    right_max = pd.concat([high.shift(-k) for k in range(1, W + 1)], axis=1).max(axis=1)
    is_swing = (high > left_max) & (high > right_max)
    event_at_i = is_swing.shift(W).fillna(False)
    idx = pd.Series(np.arange(len(df)), index=df.index, dtype="float64")
    last_event_idx = idx.where(event_at_i).ffill()
    return idx - last_event_idx
