"""Bars elapsed since the last confirmed FVG of either direction -- recency of
displacement activity, distinct from run_length (return-sign streak).
Adapted from my_indicators/dealing_range.py:109-125.
"""
import pandas as pd

META = {"name": "bars_since_fvg", "kind": "continuous", "warmup": 3, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low = df["high"], df["low"]
    event = (low > high.shift(2)) | (high < low.shift(2))
    idx = pd.Series(range(len(df)), index=df.index, dtype="float64")
    last_event_idx = idx.where(event).ffill()
    out = idx - last_event_idx
    out.iloc[:2] = float("nan")
    return out
