"""position within Bollinger band (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "bb_position", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    sma = df["close"].rolling(20).mean()
    std = df["close"].rolling(20).std()
    out = (df["close"] - sma) / (std * 2 + 1e-9)
    return out
