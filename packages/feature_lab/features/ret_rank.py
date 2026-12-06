"""Percentile rank of the current 1-bar return within a trailing 50-bar window (causal).

Hypothesis: an outlier-robust momentum — where does today's move sit in its
recent distribution (0=lowest, 1=highest)? Rank transform is immune to the fat
tails that can dominate raw returns.
"""
import numpy as np
import pandas as pd

META = {"name": "ret_rank", "kind": "continuous", "warmup": 51,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    r = df["close"].pct_change()
    # fraction of the trailing window (incl. current) at or below the current value
    return r.rolling(50).apply(lambda a: (a <= a[-1]).mean(), raw=True)
