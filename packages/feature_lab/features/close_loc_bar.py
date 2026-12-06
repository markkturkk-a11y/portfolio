"""Close location within the single bar's range: (close-low)/(high-low) (causal).

Hypothesis: closing near the high = strength carried into the next bar; near the
low = weakness. This is a ONE-bar version of %K (stoch_k uses a rolling window),
so it may be redundant with oc_change / stoch_k — the test is whether the
single-bar cut carries anything they don't.
"""
import numpy as np
import pandas as pd

META = {"name": "close_loc_bar", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    rng = (df["high"] - df["low"]).where(lambda x: x > 0, np.nan)
    return (df["close"] - df["low"]) / rng
