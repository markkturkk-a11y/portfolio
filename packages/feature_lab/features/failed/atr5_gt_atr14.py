"""ATR(5) above ATR(14): short-term volatility exceeding longer-term (binary, causal)."""
import pandas as pd

META = {"name": "atr5_gt_atr14", "kind": "binary", "warmup": 14,
        "seed": None, "author": "mark"}

def compute(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    atr5 = tr.rolling(5).mean()
    atr14 = tr.rolling(14).mean()
    return (atr5 > atr14).astype(float).where(atr14.notna())
