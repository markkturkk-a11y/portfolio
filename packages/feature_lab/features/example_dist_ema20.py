"""Distance of close from its EMA20, normalized (continuous, causal)."""
import pandas as pd

META = {"name": "dist_from_ema20", "kind": "continuous", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    ema = df["close"].ewm(span=20, adjust=False).mean()
    return (df["close"] - ema) / ema
