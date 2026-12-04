"""Signed run length of consecutive same-direction bars (causal).

Hypothesis: the length of the current up/down streak proxies momentum
persistence vs. exhaustion. Positive = up-streak length, negative = down-streak
length (e.g. +3 = three up-closes in a row). Built only from past/current
close changes, so it is causal.
"""
import numpy as np
import pandas as pd

META = {"name": "run_length", "kind": "continuous", "warmup": 2,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    sign = np.sign(df["close"].diff())            # -1/0/+1, NaN on first row
    # new run whenever the sign changes from the previous bar
    new_run = sign.ne(sign.shift()) | sign.eq(0)
    grp = new_run.cumsum()
    # position within the current same-sign run (1-based), then apply the sign
    within = grp.groupby(grp).cumcount() + 1
    out = within * sign
    return out.astype("float64")
