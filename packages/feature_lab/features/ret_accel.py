"""Return acceleration: 5-bar momentum minus its own value 5 bars ago (causal).

Hypothesis: the *change* in momentum, not its level (raw lagged returns already
died). Rising momentum vs. fading momentum may separate continuation from
exhaustion.
"""
import pandas as pd

META = {"name": "ret_accel", "kind": "continuous", "warmup": 11,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    mom = df["close"].pct_change(5)
    return mom - mom.shift(5)
