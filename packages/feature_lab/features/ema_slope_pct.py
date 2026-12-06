"""Livermore 'line of least resistance': % slope of a 100-EMA over a 20-bar lookback.

The EMA at bar t is compared with its value 20 bars earlier. EMA uses adjust=False (causal).
"""
import pandas as pd

META = {"name": "ema_slope_pct", "kind": "continuous", "warmup": 121, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    ema = df["close"].ewm(span=100, adjust=False).mean()
    ema_prev = ema.shift(20)
    return (ema - ema_prev) / ema_prev
