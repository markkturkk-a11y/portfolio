"""1-bar return lagged by 2 (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "return_lag_2", "kind": "continuous", "warmup": 3,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["close"].pct_change().shift(2)
    return out
