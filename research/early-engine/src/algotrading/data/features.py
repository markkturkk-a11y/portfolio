from __future__ import annotations

import pandas as pd


def add_atr(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Add ATR column to OHLC DataFrame. Drops rows where ATR is NaN."""
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - df["close"].shift(1)).abs(),
            (df["low"] - df["close"].shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    df = df.copy()
    df["atr"] = tr.rolling(period).mean()
    df.dropna(subset=["atr"], inplace=True)
    return df
