"""3-state trend classification: EMA(100) slope direction combined with price vs EMA.

+1 up, -1 down, 0 flat/mixed.
"""
import numpy as np
import pandas as pd

META = {"name": "trend_state_livermore", "kind": "categorical", "warmup": 121, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    close = df["close"]
    ema = close.ewm(span=100, adjust=False).mean()
    ema_prev = ema.shift(20)
    up = (ema > ema_prev) & (close > ema)
    down = (ema < ema_prev) & (close < ema)
    out = pd.Series(0.0, index=df.index)
    out[up] = 1.0
    out[down] = -1.0
    out[ema_prev.isna()] = np.nan
    return out
