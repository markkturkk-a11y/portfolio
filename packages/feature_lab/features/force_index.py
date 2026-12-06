"""Elder Force Index, EMA(13) of close-change * volume (causal, crypto-primary).

Signed price move scaled by the volume behind it. Hypothesis: a move on heavy
volume is more informative than the same move on light volume — direction *
conviction. Crypto-primary (FX volume unreliable).
"""
import pandas as pd

META = {"name": "force_index", "kind": "continuous", "warmup": 14,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    raw = df["close"].diff() * df["volume"]
    return raw.ewm(span=13, adjust=False).mean()
