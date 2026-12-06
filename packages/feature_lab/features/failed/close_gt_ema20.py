"""Close above its EMA20 (binary, causal)."""
import pandas as pd

META = {"name": "close_gt_ema20", "kind": "binary", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    ema = df["close"].ewm(span=20, adjust=False).mean()
    return (df["close"] > ema).astype(float)
