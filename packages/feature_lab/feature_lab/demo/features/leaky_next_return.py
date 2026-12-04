"""A deliberately broken feature for the demo: tomorrow's return, available today (planted look-ahead).

shift(-1) reads the next row, so the value at row i uses row i + 1. Feature Lab's leakage check recomputes the
feature on data cut at sampled dates and should report it as LEAK. Do not copy this into features/.
"""
import pandas as pd

META = {"name": "leaky_next_return", "kind": "continuous", "warmup": 1,
        "seed": None, "author": "demo"}


def compute(df: pd.DataFrame) -> pd.Series:
    return df["close"].shift(-1) / df["close"] - 1.0
