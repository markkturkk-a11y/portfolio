"""Binary: did close break a "strong" pivot (a swing also confirmed by a
same-direction FVG) this bar? Stricter/rarer subset of a plain break-of-structure.
Adapted from my_strategies/smc_breakout.py:130-132 (shares state construction with
structure_bias_state).
"""
import pandas as pd

META = {"name": "is_strong_pivot_break", "kind": "binary", "warmup": 23, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]

    swing_high_confirmed = (high.shift(2) < high.shift(1)) & (high < high.shift(1))
    swing_low_confirmed = (low.shift(2) > low.shift(1)) & (low > low.shift(1))
    swing_high_val = high.shift(1).where(swing_high_confirmed)
    swing_low_val = low.shift(1).where(swing_low_confirmed)

    is_bullish_fvg = high.shift(2) < low
    is_bearish_fvg = low.shift(2) > high

    strong_high = swing_high_val.where(is_bearish_fvg).ffill()
    strong_low = swing_low_val.where(is_bullish_fvg).ffill()

    flag = ((close > strong_high).fillna(False) | (close < strong_low).fillna(False)).astype("float64")
    flag[strong_high.isna() & strong_low.isna()] = float("nan")
    return flag
