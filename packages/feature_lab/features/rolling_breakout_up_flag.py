"""Binary: close breaks above the prior 20-bar high (causal, excludes current bar).

Adapted from my_strategies/directional_ml_breakout.py:58-64.
"""
import pandas as pd

META = {"name": "rolling_breakout_up_flag", "kind": "binary", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    recent_high = df["high"].shift(1).rolling(20).max()
    return (df["close"] > recent_high).astype("float64").where(recent_high.notna())
