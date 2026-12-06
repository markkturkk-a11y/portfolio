"""Signed size of the most recently confirmed 3-candle Fair Value Gap, as a
fraction of price, carried forward until the next FVG (core SMC displacement
primitive). FVG at middle i-1, confirmed at i, uses only bars i-2..i -- already
causal, no adaptation needed. Adapted from my_indicators/dealing_range.py:109-125.
"""
import pandas as pd

META = {"name": "fvg_gap_size_frac", "kind": "continuous", "warmup": 3, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    bull = low > high.shift(2)
    bear = high < low.shift(2)
    val = pd.Series(float("nan"), index=df.index)
    val[bull] = (low[bull] - high.shift(2)[bull]) / close[bull]
    val[bear] = -(low.shift(2)[bear] - high[bear]) / close[bear]
    return val.ffill()
