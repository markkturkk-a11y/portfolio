"""Signed, ATR-normalized overshoot beyond the prior 20-bar high/low (0 if inside).

Adapted from my_strategies/reverse_triangle.py:58-65 (recent_high/recent_low
already exclude the current bar via the source's [:-1] deque slice).
"""
import numpy as np
import pandas as pd

META = {"name": "breakout_overshoot_atr", "kind": "continuous", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    recent_high = high.shift(1).rolling(20).max()
    recent_low = low.shift(1).rolling(20).min()
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    out = pd.Series(0.0, index=df.index)
    up = close > recent_high
    down = close < recent_low
    out[up] = (close[up] - recent_high[up]) / atr[up]
    out[down] = (close[down] - recent_low[down]) / atr[down]
    out[recent_high.isna()] = np.nan
    return out
