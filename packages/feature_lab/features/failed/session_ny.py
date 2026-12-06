"""UTC hour in [13,21) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "session_ny", "kind": "binary", "warmup": 0,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    h = df["ts"].dt.hour
    out = ((h >= 13) & (h < 21)).astype(float)
    return out
