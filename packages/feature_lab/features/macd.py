"""MACD line = EMA12-EMA26 (ABSOLUTE price-scale; BANNED) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "macd", "kind": "continuous", "warmup": 26,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    e12 = df["close"].ewm(span=12, adjust=False).mean()
    e26 = df["close"].ewm(span=26, adjust=False).mean()
    out = e12 - e26
    return out
