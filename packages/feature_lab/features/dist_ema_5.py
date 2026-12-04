"""(close-EMA5)/EMA5 (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "dist_ema_5", "kind": "continuous", "warmup": 5,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    e = df["close"].ewm(span=5, adjust=False).mean()
    out = (df["close"] - e) / e
    return out
