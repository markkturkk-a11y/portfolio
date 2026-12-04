"""Causal proxy for my_strategies/predictors.py's deep-forecast decision rule.

The original (Chronos/TimesFM/Moirai/Toto) forecasts close 15 bars ahead with a
trained model, compares |predicted-current| to ATR -- not implementable as a
deterministic compute(). This substitutes an OLS-trend extrapolation over the
same horizon, ATR-normalized. Adapted from predictors.py:36-49
(prediction_length=15, diff = predicted_close_15 - current_close, vs ATR).
"""
import pandas as pd

META = {"name": "linreg_forecast_atr_ratio", "kind": "continuous", "warmup": 21, "seed": None}

HORIZON = 15


def compute(df: pd.DataFrame) -> pd.Series:
    close = df["close"]
    high, low = df["high"], df["low"]
    x = pd.Series(range(len(df)), index=df.index, dtype="float64")
    cov = close.rolling(20).cov(x)
    var = x.rolling(20).var()
    slope = cov / var
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    return slope * HORIZON / atr
