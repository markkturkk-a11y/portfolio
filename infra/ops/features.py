"""Indicator overlays for the trade charts: the 20-bar EMA and the MACD histogram.

Reduced for the public copy. The private module computed about 30 features for the
XGBoost trade filter; only the two columns that chart_renderer.py draws are kept,
with the same formulas.
"""
from __future__ import annotations

import pandas as pd


def add_ema_20(df: pd.DataFrame) -> pd.DataFrame:
    df["ema_20"] = df["close"].ewm(span=20, adjust=False).mean()
    return df


def add_macd_hist(df: pd.DataFrame) -> pd.DataFrame:
    ema12 = df["close"].ewm(span=12, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    df["macd_hist"] = macd - macd.ewm(span=9, adjust=False).mean()
    return df


def build_features(df_raw: pd.DataFrame) -> pd.DataFrame:
    df = df_raw.copy()
    df = add_ema_20(df)
    df = add_macd_hist(df)
    return df.dropna().reset_index(drop=True)
