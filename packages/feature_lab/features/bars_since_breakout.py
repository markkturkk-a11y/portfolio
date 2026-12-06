"""Bars elapsed since close last broke outside the trailing 20-bar Donchian channel.

Adapted from my_strategies/reverse_triangle_chronos.py:64-68.
"""
import numpy as np
import pandas as pd

META = {"name": "bars_since_breakout", "kind": "continuous", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    recent_high = high.shift(1).rolling(20).max()
    recent_low = low.shift(1).rolling(20).min()
    event = (close > recent_high) | (close < recent_low)
    idx = pd.Series(range(len(df)), index=df.index, dtype="float64")
    last_event_idx = idx.where(event).ffill()
    out = idx - last_event_idx
    out[recent_high.isna()] = np.nan
    return out
