"""Mirror of dist_to_confirmed_swing_high_pips for swing lows (window=3, confirmed at j+3)."""
import pandas as pd

META = {"name": "dist_to_confirmed_swing_low_pips", "kind": "continuous", "warmup": 20, "seed": None}

PIP = 0.0001
W = 3


def compute(df: pd.DataFrame) -> pd.Series:
    low = df["low"]
    close = df["close"]
    left_min = pd.concat([low.shift(k) for k in range(1, W + 1)], axis=1).min(axis=1)
    right_min = pd.concat([low.shift(-k) for k in range(1, W + 1)], axis=1).min(axis=1)
    is_swing = (low < left_min) & (low < right_min)
    last_low = low.where(is_swing).shift(W).ffill()
    return (close - last_low) / PIP
