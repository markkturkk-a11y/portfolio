"""Volume above its own 20-bar SMA (binary, causal)."""
import pandas as pd

META = {"name": "vol_gt_ma20", "kind": "binary", "warmup": 20,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    ma = df["volume"].rolling(20).mean()
    return (df["volume"] > ma).astype(float).where(ma.notna())
