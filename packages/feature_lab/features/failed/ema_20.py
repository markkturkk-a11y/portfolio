"""EMA20 absolute level (ABSOLUTE; BANNED) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "ema_20", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["close"].ewm(span=20, adjust=False).mean()
    return out
