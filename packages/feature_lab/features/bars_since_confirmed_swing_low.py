"""Bars elapsed since the last confirmed fractal swing low (window=3), causal."""
import numpy as np
import pandas as pd

META = {"name": "bars_since_confirmed_swing_low", "kind": "continuous", "warmup": 20, "seed": None}

W = 3


def compute(df: pd.DataFrame) -> pd.Series:
    low = df["low"]
    left_min = pd.concat([low.shift(k) for k in range(1, W + 1)], axis=1).min(axis=1)
    right_min = pd.concat([low.shift(-k) for k in range(1, W + 1)], axis=1).min(axis=1)
    is_swing = (low < left_min) & (low < right_min)
    event_at_i = is_swing.shift(W).fillna(False)
    idx = pd.Series(np.arange(len(df)), index=df.index, dtype="float64")
    last_event_idx = idx.where(event_at_i).ffill()
    return idx - last_event_idx
