"""ATR(5) normalized by close: short-window volatility (continuous, causal)."""
import pandas as pd

META = {"name": "atr_5", "kind": "continuous", "warmup": 5,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.rolling(5).mean() / df["close"]
