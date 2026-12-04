"""EMA10 > EMA20 (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "ema10_above_20", "kind": "binary", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    e10 = df["close"].ewm(span=10, adjust=False).mean()
    e20 = df["close"].ewm(span=20, adjust=False).mean()
    out = (e10 > e20).astype(float)
    return out
