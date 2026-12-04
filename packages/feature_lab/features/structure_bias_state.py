"""Persistent SMC market-structure bias regime (+1 bullish / -1 bearish / 0 neutral).

Flips on break-of-structure concurrent with a same-direction FVG, or on breaking a
"strong" (FVG-confirmed) pivot; otherwise persists. Adapted from
my_strategies/smc_breakout.py:104-142. Swing fractal here uses window=1
(high[i-2]<high[i-1]>high[i], confirmed at i) -- already causal as written.
"""
import numpy as np
import pandas as pd

META = {"name": "structure_bias_state", "kind": "categorical", "warmup": 23, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]

    swing_high_confirmed = (high.shift(2) < high.shift(1)) & (high < high.shift(1))
    swing_low_confirmed = (low.shift(2) > low.shift(1)) & (low > low.shift(1))
    swing_high_val = high.shift(1).where(swing_high_confirmed)
    swing_low_val = low.shift(1).where(swing_low_confirmed)
    last_swing_high = swing_high_val.ffill()
    last_swing_low = swing_low_val.ffill()

    is_bullish_fvg = high.shift(2) < low
    is_bearish_fvg = low.shift(2) > high

    strong_high = swing_high_val.where(is_bearish_fvg).ffill()
    strong_low = swing_low_val.where(is_bullish_fvg).ffill()

    is_bos_up = close > last_swing_high
    is_bos_down = close < last_swing_low
    is_strong_high_broken = (close > strong_high).fillna(False)
    is_strong_low_broken = (close < strong_low).fillna(False)

    up_event = (is_bos_up & is_bullish_fvg) | is_strong_high_broken
    down_event = ((is_bos_down & is_bearish_fvg) | is_strong_low_broken) & ~up_event

    bias_event = pd.Series(np.nan, index=df.index)
    bias_event[up_event] = 1.0
    bias_event[down_event] = -1.0
    bias = bias_event.ffill().fillna(0.0)
    bias[last_swing_high.isna() & last_swing_low.isna()] = np.nan
    return bias
