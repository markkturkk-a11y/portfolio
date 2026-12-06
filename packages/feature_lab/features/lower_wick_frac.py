"""Lower-wick fraction of the bar (causal price action).

Hypothesis: a long lower wick = intrabar rejection of lower prices (buyers
stepped in) -> bullish pressure into the next bar. Single-bar shape, orthogonal
to return level / moving-average distance.
"""
import numpy as np
import pandas as pd

META = {"name": "lower_wick_frac", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    rng = (df["high"] - df["low"]).where(lambda x: x > 0, np.nan)  # flat bar -> NaN, never inf
    body_low = df[["open", "close"]].min(axis=1)
    return (body_low - df["low"]) / rng
