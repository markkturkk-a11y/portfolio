"""EMA5 > EMA10 (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "ema5_above_10", "kind": "binary", "warmup": 10,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    e5 = df["close"].ewm(span=5, adjust=False).mean()
    e10 = df["close"].ewm(span=10, adjust=False).mean()
    out = (e5 > e10).astype(float)
    return out
