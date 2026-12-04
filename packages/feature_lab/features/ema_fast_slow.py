"""(EMA5-EMA20)/EMA20 (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "ema_fast_slow", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    e5 = df["close"].ewm(span=5, adjust=False).mean()
    e20 = df["close"].ewm(span=20, adjust=False).mean()
    out = (e5 - e20) / e20
    return out
