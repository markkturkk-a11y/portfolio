"""Location of close within the trailing 20-bar high/low channel (extrema-based;
left unclipped so breakout bars read >1 or <0, unlike bb_position which is
std/mean-based). Adapted from my_strategies/triangle_breakout.py:57-58.
"""
import pandas as pd

META = {"name": "donchian_position_pct", "kind": "continuous", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    recent_high = high.shift(1).rolling(20).max()
    recent_low = low.shift(1).rolling(20).min()
    return (close - recent_low) / (recent_high - recent_low)
