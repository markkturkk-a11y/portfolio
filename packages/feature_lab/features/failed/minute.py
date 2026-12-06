"""minute of hour (DEGENERATE on h1 data) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "minute", "kind": "categorical", "warmup": 0,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["ts"].dt.minute.astype(float)
    return out
