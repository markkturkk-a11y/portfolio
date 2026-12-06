"""Signed distance (pips) from close to the last CONFIRMED fractal swing high (window=3).

A swing high at j needs 3 bars on each side to confirm and only becomes known at
j+3 -> the boolean/level series is shifted forward by w before use, so nothing at
row i ever reads data beyond row i.
"""
import pandas as pd

META = {"name": "dist_to_confirmed_swing_high_pips", "kind": "continuous", "warmup": 20, "seed": None}

PIP = 0.0001
W = 3


def compute(df: pd.DataFrame) -> pd.Series:
    high = df["high"]
    close = df["close"]
    left_max = pd.concat([high.shift(k) for k in range(1, W + 1)], axis=1).max(axis=1)
    right_max = pd.concat([high.shift(-k) for k in range(1, W + 1)], axis=1).max(axis=1)
    is_swing = (high > left_max) & (high > right_max)
    last_high = high.where(is_swing).shift(W).ffill()
    return (close - last_high) / PIP
