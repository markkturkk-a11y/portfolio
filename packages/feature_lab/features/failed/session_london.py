"""UTC hour in [8,16) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "session_london", "kind": "binary", "warmup": 0,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    h = df["ts"].dt.hour
    out = ((h >= 8) & (h < 16)).astype(float)
    return out
