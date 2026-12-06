"""Width of the trailing 20-bar Donchian channel, ATR-normalized -- range
compression ("triangle narrowing") ahead of a breakout. Adapted from
my_strategies/reverse_triangle_chronos.py:58-59 (same computation appears in
triangle_breakout.py and triangle_chronos.py).
"""
import pandas as pd

META = {"name": "donchian_squeeze_ratio", "kind": "continuous", "warmup": 21, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    recent_high = high.shift(1).rolling(20).max()
    recent_low = low.shift(1).rolling(20).min()
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    return (recent_high - recent_low) / atr
