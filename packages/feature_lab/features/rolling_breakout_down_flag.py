"""Binary: close breaks below the prior 20-bar low (causal, excludes current bar).

Adapted from my_strategies/directional_ml_breakout.py:59-65.
"""
import pandas as pd

META = {"name": "rolling_breakout_down_flag", "kind": "binary", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    recent_low = df["low"].shift(1).rolling(20).min()
    return (df["close"] < recent_low).astype("float64").where(recent_low.notna())
