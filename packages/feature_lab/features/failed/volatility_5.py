"""rolling std of 1-bar returns (5) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "volatility_5", "kind": "continuous", "warmup": 5,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    out = df["close"].pct_change().rolling(5).std()
    return out
