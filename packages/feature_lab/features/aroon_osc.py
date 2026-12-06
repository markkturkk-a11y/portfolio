"""Aroon oscillator over 25 bars (causal).

100*(bars-since-lowest - bars-since-highest)/(N-1), range [-100, 100].
Positive => the recent high is fresher than the recent low (up-bias); negative
=> the low is fresher. Hypothesis: encodes trend direction via *timing of
extremes*, a different construction from stoch_k's price-position — so it may be
non-redundant with the oscillator family.
"""
import numpy as np
import pandas as pd

META = {"name": "aroon_osc", "kind": "continuous", "warmup": 25,
        "seed": None, "author": "mark"}

_N = 25


def compute(df: pd.DataFrame) -> pd.Series:
    # argmax/argmin position within the window: 0 = oldest, N-1 = most recent bar
    hi_pos = df["high"].rolling(_N).apply(np.argmax, raw=True)
    lo_pos = df["low"].rolling(_N).apply(np.argmin, raw=True)
    return 100.0 * (hi_pos - lo_pos) / (_N - 1)
