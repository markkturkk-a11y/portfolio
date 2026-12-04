"""Rolling realized kurtosis of 1-bar returns over 20 bars (causal).

Hypothesis: fat-tailed windows (high kurtosis) mark unstable/tail regimes.
Likely a context feature (regime) rather than a standalone direction bet.
"""
import pandas as pd

META = {"name": "kurt_20", "kind": "continuous", "warmup": 21,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    r = df["close"].pct_change()
    return r.rolling(20).kurt()
