"""Realized 15-bar drift, ATR-normalized -- naive momentum-continuation proxy for
the forecast-vs-ATR decision rule in my_strategies/predictors.py:29-49. Uses the
already-elapsed diff instead of a forecast diff, so it is fully causal.
"""
import pandas as pd

META = {"name": "drift_atr_ratio_15", "kind": "continuous", "warmup": 16, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    close = df["close"]
    high, low = df["high"], df["low"]
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    return (close - close.shift(15)) / atr
