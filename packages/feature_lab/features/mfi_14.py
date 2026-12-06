"""Money Flow Index, period 14 (causal, crypto-primary).

RSI weighted by dollar volume (typical_price * volume). Hypothesis: volume-
confirmed reversion — overbought/oversold that "cost" volume matters more.
Different construction from obv_dist. FX volume is unreliable, so expect this to
carry on BTC/ETH and fail on EURUSD.
"""
import numpy as np
import pandas as pd

META = {"name": "mfi_14", "kind": "continuous", "warmup": 15,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    rmf = tp * df["volume"]
    up = tp > tp.shift(1)
    pos = rmf.where(up, 0.0).rolling(14).sum()
    neg = rmf.where(tp < tp.shift(1), 0.0).rolling(14).sum()
    neg = neg.where(neg > 0, np.nan)  # all-up window -> NaN, never inf
    mfr = pos / neg
    return 100.0 - 100.0 / (1.0 + mfr)
