"""Chaikin Money Flow over 20 bars (causal, crypto-primary).

Volume weighted by where each bar closed in its range (money-flow multiplier),
summed and normalized by volume. Hypothesis: sustained buying/selling pressure
via close location * volume — distinct from OBV's sign-of-change weighting.
Crypto-primary.
"""
import numpy as np
import pandas as pd

META = {"name": "cmf_20", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    rng = (df["high"] - df["low"]).where(lambda x: x > 0, np.nan)  # flat bar -> NaN
    mfm = ((df["close"] - df["low"]) - (df["high"] - df["close"])) / rng
    mfv = (mfm * df["volume"]).fillna(0.0)  # flat bars contribute no money flow
    den = df["volume"].rolling(20).sum()
    den = den.where(den > 0, np.nan)
    return mfv.rolling(20).sum() / den
