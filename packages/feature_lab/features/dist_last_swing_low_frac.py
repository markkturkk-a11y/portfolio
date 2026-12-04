"""Mirror of dist_last_swing_high_frac for confirmed swing lows (window=3)."""
import pandas as pd

META = {"name": "dist_last_swing_low_frac", "kind": "continuous", "warmup": 10, "seed": None}

W = 3


def compute(df: pd.DataFrame) -> pd.Series:
    low, close = df["low"], df["close"]
    left_min = pd.concat([low.shift(k) for k in range(1, W + 1)], axis=1).min(axis=1)
    right_min = pd.concat([low.shift(-k) for k in range(1, W + 1)], axis=1).min(axis=1)
    is_swing = (low < left_min) & (low < right_min)
    last_low = low.where(is_swing).shift(W).ffill()
    return (close - last_low) / close
