"""Normalized distance from close to the most recently CONFIRMED fractal swing
high (window=3), as a fraction of price -- a structural memory level that
persists until the next swing confirms, unlike dist_hi_20's sliding window.
A swing at j needs 3 bars on each side; confirmed at j+3, so the level/boolean is
shifted forward by 3 before use -- nothing at row i reads beyond row i.
Adapted from my_indicators/dealing_range.py:88-106 / entry_model.py:160-171.
"""
import pandas as pd

META = {"name": "dist_last_swing_high_frac", "kind": "continuous", "warmup": 10, "seed": None}

W = 3


def compute(df: pd.DataFrame) -> pd.Series:
    high, close = df["high"], df["close"]
    left_max = pd.concat([high.shift(k) for k in range(1, W + 1)], axis=1).max(axis=1)
    right_max = pd.concat([high.shift(-k) for k in range(1, W + 1)], axis=1).max(axis=1)
    is_swing = (high > left_max) & (high > right_max)
    last_high = high.where(is_swing).shift(W).ffill()
    return (last_high - close) / close
