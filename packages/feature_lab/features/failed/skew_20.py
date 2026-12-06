"""Rolling realized skewness of 1-bar returns over 20 bars (causal).

Hypothesis (skewness premium): assets exhibiting negative realized skew tend to
earn higher subsequent returns as compensation for crash risk. Orthogonal to
both return level and volatility — a bet the current survivor set cannot express.
"""
import pandas as pd

META = {"name": "skew_20", "kind": "continuous", "warmup": 21,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    r = df["close"].pct_change()
    return r.rolling(20).skew()
