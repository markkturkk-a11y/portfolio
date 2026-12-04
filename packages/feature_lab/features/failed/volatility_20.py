"""rolling std of 1-bar returns (20) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "volatility_20", "kind": "continuous", "warmup": 21,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["close"].pct_change().rolling(20).std()
    return out
