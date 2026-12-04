"""Amihud illiquidity: 20-bar mean of |return| / volume (causal, crypto-primary).

Price impact per unit volume. Hypothesis: an illiquidity/context measure —
illiquid windows behave differently — rather than a direction bet. Crypto-primary
(FX volume unreliable).
"""
import numpy as np
import pandas as pd

META = {"name": "amihud", "kind": "continuous", "warmup": 21,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    r = df["close"].pct_change().abs()
    vol = df["volume"].where(df["volume"] > 0, np.nan)  # zero volume -> NaN, never inf
    return (r / vol).rolling(20).mean()
