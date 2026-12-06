"""ATR(14) normalized by close (reference)."""
import pandas as pd
META = {"name": "atr_14", "kind": "continuous", "warmup": 14, "seed": None}
def compute(df: pd.DataFrame) -> pd.Series:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.rolling(14).mean() / df["close"]
