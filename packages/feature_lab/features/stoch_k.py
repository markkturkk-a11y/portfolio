"""Stochastic %K(14) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "stoch_k", "kind": "continuous", "warmup": 14,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    lo = df["low"].rolling(14).min()
    hi = df["high"].rolling(14).max()
    out = 100 * (df["close"] - lo) / (hi - lo + 1e-9)
    return out
