"""Lo-MacKinlay-style variance ratio, k=5 over a 60-bar window (causal).

VR = var(5-bar return) / (5 * var(1-bar return)). VR>1 => returns trend
(positive autocorrelation); VR<1 => they mean-revert. Hypothesis: this measures
the regime that *drives* the surviving mean-reversion signal, so it may work as
context even where raw direction bets fail.
"""
import numpy as np
import pandas as pd

META = {"name": "variance_ratio", "kind": "continuous", "warmup": 66,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    r1 = df["close"].pct_change()
    rk = df["close"].pct_change(5)
    num = rk.rolling(60).var()
    den = 5.0 * r1.rolling(60).var()
    den = den.where(den > 0, np.nan)  # flat window -> NaN, never inf
    return num / den
