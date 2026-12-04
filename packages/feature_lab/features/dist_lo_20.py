"""Distance above the 20-bar low: close / rolling_min(low, 20) - 1 (causal).

>=0 always; 0 = new 20-bar low, larger = further rally off the low. Hypothesis:
mirror of dist_hi_20 — proximity to a recent trough as a reversion/continuation
cue. Uses only past/current lows.
"""
import pandas as pd

META = {"name": "dist_lo_20", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    roll_lo = df["low"].rolling(20).min()  # strictly positive prices -> no inf
    return df["close"] / roll_lo - 1.0
