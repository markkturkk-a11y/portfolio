"""volume / MA20(volume) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "volume_ratio", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["volume"] / (df["volume"].rolling(20).mean() + 1e-9)
    return out
