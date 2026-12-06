"""20-bar return (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "return_20", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["close"].pct_change(20)
    return out
