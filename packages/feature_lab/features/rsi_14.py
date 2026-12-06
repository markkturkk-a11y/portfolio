"""RSI(14) (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "rsi_14", "kind": "continuous", "warmup": 14,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    delta = df["close"].diff()
    gain = delta.where(delta > 0, 0.0)
    loss = (-delta).where(delta < 0, 0.0)
    ag = gain.ewm(alpha=1/14, min_periods=14).mean()
    al = loss.ewm(alpha=1/14, min_periods=14).mean()
    rs = ag / (al + 1e-9)
    out = 100 - (100 / (1 + rs))
    return out
