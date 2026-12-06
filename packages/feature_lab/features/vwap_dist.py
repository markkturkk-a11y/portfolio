"""Distance of close from a rolling 20-bar VWAP (causal, crypto-primary).

(close - vwap)/vwap, where vwap is volume-weighted over the window. Hypothesis:
a volume-weighted analogue of dist_ema — reversion toward where volume actually
traded. Redundancy risk vs. dist_ema_* is part of the test. Crypto-primary.
"""
import numpy as np
import pandas as pd

META = {"name": "vwap_dist", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    num = (tp * df["volume"]).rolling(20).sum()
    den = df["volume"].rolling(20).sum()
    den = den.where(den > 0, np.nan)  # zero-volume window -> NaN, never inf
    vwap = num / den
    return (df["close"] - vwap) / vwap
