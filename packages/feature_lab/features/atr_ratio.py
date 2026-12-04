"""ATR(5)/ATR(14) ratio (causal). Ported from strategies/03_rwbot/features.py."""
import numpy as np
import pandas as pd

META = {"name": "atr_ratio", "kind": "continuous", "warmup": 14,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    out = tr.rolling(5).mean() / (tr.rolling(14).mean() + 1e-9)
    return out
