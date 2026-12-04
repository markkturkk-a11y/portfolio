"""Slope of an OLS fit to log(close) over 20 bars (causal).

The per-bar drift of a straight-line fit through recent log-prices: sign = trend
direction, magnitude = trend strength. Scale-free (log returns). Hypothesis: a
smoother, noise-averaged momentum than raw lagged returns (which died).
Computed as rolling cov(logP, t) / var(t) with a fixed integer time ramp.
"""
import numpy as np
import pandas as pd

META = {"name": "reg_slope", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    y = np.log(df["close"])
    x = pd.Series(np.arange(len(df), dtype="float64"), index=df.index)
    cov = y.rolling(20).cov(x)
    var = x.rolling(20).var()          # variance of a fixed ramp -> constant > 0
    return cov / var
