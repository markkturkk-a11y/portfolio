"""Signed size of a newly-confirmed 3-bar Fair Value Gap AT the confirming bar,
ATR-normalized (0 elsewhere -- sparse, not carried forward; contrast with
fvg_gap_size_frac which persists the last value). Adapted from
my_strategies/s05_ifvg_validate.py:93-102.
"""
import pandas as pd

META = {"name": "fvg_gap_size_atr", "kind": "continuous", "warmup": 17, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    bull = low > high.shift(2)
    bear = high < low.shift(2)
    gap = pd.Series(0.0, index=df.index)
    gap[bull] = low[bull] - high.shift(2)[bull]
    gap[bear] = -(low.shift(2)[bear] - high[bear])
    out = gap / atr
    out[atr.isna()] = float("nan")
    return out
