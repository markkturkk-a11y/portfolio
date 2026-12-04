"""Williams %R(14) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "williams_r", "kind": "continuous", "warmup": 14,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    lo = df["low"].rolling(14).min()
    hi = df["high"].rolling(14).max()
    out = -100 * (hi - df["close"]) / (hi - lo + 1e-9)
    return out
