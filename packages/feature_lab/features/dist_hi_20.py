"""Distance below the 20-bar high: close / rolling_max(high, 20) - 1 (causal).

<=0 always; 0 = new 20-bar high, more negative = deeper pullback. Hypothesis:
distance from a recent high drives reversion differently than distance from an
EMA (uses the extreme, not the average). Uses only past/current highs.
"""
import pandas as pd

META = {"name": "dist_hi_20", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    roll_hi = df["high"].rolling(20).max()  # strictly positive prices -> no inf
    return df["close"] / roll_hi - 1.0
