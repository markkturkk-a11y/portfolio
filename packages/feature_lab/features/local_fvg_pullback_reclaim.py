"""Binary: within a fresh local 3-bar FVG, did close reclaim back beyond the gap's
far edge in the same bar (pullback-and-reclaim entry trigger)?
Adapted from my_strategies/smc_breakout.py:164-182.
"""
import pandas as pd

META = {"name": "local_fvg_pullback_reclaim", "kind": "binary", "warmup": 5, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    is_fvg_bull_local = high.shift(2) < low
    is_fvg_bear_local = low.shift(2) > high
    trigger_buy = is_fvg_bull_local & (close >= high.shift(2))
    trigger_sell = is_fvg_bear_local & (close <= low.shift(2))
    out = (trigger_buy | trigger_sell).astype("float64")
    out.iloc[:2] = float("nan")
    return out
