"""day of week (0=Mon) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "dayofweek", "kind": "categorical", "warmup": 0,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["ts"].dt.dayofweek.astype(float)
    return out
