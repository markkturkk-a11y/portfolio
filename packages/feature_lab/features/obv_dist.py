"""OBV distance from its EMA20 (normalized) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "obv_dist", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    step = df["close"].diff().apply(lambda x: 0.0 if x != x else (1.0 if x > 0 else (-1.0 if x < 0 else 0.0)))
    obv = (step * df["volume"]).cumsum()
    obv_ema = obv.ewm(span=20, adjust=False).mean()
    out = (obv - obv_ema) / (obv_ema.abs() + 1e-9)
    return out
