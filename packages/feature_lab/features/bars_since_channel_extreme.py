"""Freshness of the current rolling-channel high: bars since the trailing 20-bar
high was actually set (0 = set last bar, 19 = about to roll off).
Adapted from my_strategies/triangle_breakout.py:32-33, 57-58.
"""
import numpy as np
import pandas as pd

META = {"name": "bars_since_channel_extreme", "kind": "continuous", "warmup": 21, "seed": None}

N = 20


def compute(df: pd.DataFrame) -> pd.Series:
    high = df["high"].shift(1)

    def _argmax_pos(a: np.ndarray) -> float:
        return float(np.argmax(a))

    idx_of_max = high.rolling(N).apply(_argmax_pos, raw=True)
    return (N - 1) - idx_of_max
