"""1-bar log return (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "log_return_1", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = np.log(df["close"] / df["close"].shift(1))
    return out
