"""Volatility-normalized momentum: 10-bar return / rolling std of 1-bar returns (causal).

Hypothesis: the *correct* form of the short-term signal that works — a move's
z-score (how big relative to recent noise), not its raw size. May extract signal
the raw oscillators leave at the tails. Redundancy risk against the existing
mean-reversion set is itself the thing being tested.
"""
import numpy as np
import pandas as pd

META = {"name": "ret_zscore", "kind": "continuous", "warmup": 11,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    mom = df["close"].pct_change(10)
    vol = df["close"].pct_change().rolling(10).std()
    vol = vol.where(vol > 0, np.nan)  # flat window -> NaN, never inf
    return mom / vol
