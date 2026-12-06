"""MACD histogram negative (12/26/9): momentum accelerating down (binary, causal)."""
import pandas as pd

META = {"name": "macd_hist_neg", "kind": "binary", "warmup": 35,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    close = df["close"]
    macd = (close.ewm(span=12, adjust=False).mean()
            - close.ewm(span=26, adjust=False).mean())
    signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - signal
    return (hist < 0).astype(float)
