"""Upper-wick fraction of the bar (causal price action).

Hypothesis: a long upper wick = intrabar rejection of higher prices (sellers
capped it) -> bearish pressure into the next bar. Mirror of lower_wick_frac.
"""
import numpy as np
import pandas as pd

META = {"name": "upper_wick_frac", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    rng = (df["high"] - df["low"]).where(lambda x: x > 0, np.nan)
    body_high = df[["open", "close"]].max(axis=1)
    return (df["high"] - body_high) / rng
