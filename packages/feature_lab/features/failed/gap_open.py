"""Open-to-prior-close gap: open / close.shift(1) - 1 (causal).

Hypothesis: an opening gap reflects information arriving between bars; the next
return may continue or fade it. Economically meaningful across FX sessions;
near-zero on 24/7 crypto, where it should carry little.
"""
import pandas as pd

META = {"name": "gap_open", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "mark"}


def compute(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)  # strictly past; positive prices -> no inf
    return df["open"] / prev_close - 1.0
