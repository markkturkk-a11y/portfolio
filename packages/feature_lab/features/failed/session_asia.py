"""UTC hour in [0,8) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "session_asia", "kind": "binary", "warmup": 0,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    h = df["ts"].dt.hour
    out = ((h >= 0) & (h < 8)).astype(float)
    return out
