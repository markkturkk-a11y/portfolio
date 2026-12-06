"""close 1 bar ago (ABSOLUTE price; BANNED) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "close_lag_1", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["close"].shift(1)
    return out
