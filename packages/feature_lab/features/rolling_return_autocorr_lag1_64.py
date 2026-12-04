"""64-bar rolling lag-1 autocorrelation of 1-bar log returns -- momentum-vs-mean-
reversion regime measure, over the same window the strategy feeds to its ML
context. Adapted from my_strategies/triangle_chronos.py:32,50 (close_history
deque, maxlen=64). Uses pandas' native rolling().corr() (vectorized) between r
and r.shift(1) rather than a per-window python callback -- same trailing-window
definition, much cheaper for the leakage check's repeated recomputation.
"""
import numpy as np
import pandas as pd

META = {"name": "rolling_return_autocorr_lag1_64", "kind": "continuous", "warmup": 66, "seed": None}

WINDOW = 64


def compute(df: pd.DataFrame) -> pd.Series:
    r = np.log(df["close"] / df["close"].shift(1))
    return r.rolling(WINDOW).corr(r.shift(1))
