"""True Strength Index (25, 13) (causal).

Double-EMA-smoothed momentum normalized by double-EMA-smoothed |momentum|,
scaled to [-100, 100]. Hypothesis: a denoised directional momentum that may keep
signal where single-smoothed oscillators are too noisy. EMAs use adjust=False
(causal, truncation-stable).
"""
import numpy as np
import pandas as pd

META = {"name": "tsi", "kind": "continuous", "warmup": 40,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    m = df["close"].diff()
    m2 = m.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    a2 = m.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    a2 = a2.where(a2 > 0, np.nan)  # flat-price window -> NaN, never inf
    return 100.0 * m2 / a2
