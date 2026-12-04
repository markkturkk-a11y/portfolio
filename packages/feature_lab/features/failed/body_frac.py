"""Body fraction of the bar range: |close-open| / (high-low) (causal).

Hypothesis: a large body = directional conviction; a small body (doji) =
indecision. Not a direction bet by itself — a candidate regime/context feature
(is the current bar decisive?).
"""
import numpy as np
import pandas as pd

META = {"name": "body_frac", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    rng = (df["high"] - df["low"]).where(lambda x: x > 0, np.nan)
    return (df["close"] - df["open"]).abs() / rng
