"""Renders trade entry/close charts as PNG bytes using mplfinance."""
from __future__ import annotations

import io

import mplfinance as mpf
import pandas as pd

from features import build_features


def _prepare_ohlc(candles_df: pd.DataFrame) -> pd.DataFrame:
    df = candles_df.set_index("time")
    df = df.rename(columns={
        "open": "Open", "high": "High", "low": "Low",
        "close": "Close", "volume": "Volume",
    })
    return df[["Open", "High", "Low", "Close", "Volume"]]


def render_chart(
    candles_df: pd.DataFrame,
    entry: float,
    sl: float,
    tp: float,
    digits: int,
    exit_price: float | None = None,
) -> bytes:
    """Render a candlestick chart with EMA20/MACD-histogram overlays and
    entry/SL/TP lines. If exit_price is given, adds a horizontal line at
    that price for a close-event chart. A horizontal line spans the full
    chart width regardless of x-axis position, so unlike a scatter marker
    tied to an exact candle timestamp, it always renders.
    """
    ohlc = _prepare_ohlc(candles_df)
    features_df = build_features(candles_df)

    addplots = []
    if len(features_df) > 0:
        indexed_features = features_df.set_index("time")
        ema_series = indexed_features["ema_20"].reindex(ohlc.index)
        addplots.append(mpf.make_addplot(ema_series, color="orange", width=0.8))

        macd_series = indexed_features["macd_hist"].reindex(ohlc.index)
        addplots.append(
            mpf.make_addplot(macd_series, panel=2, type="bar", color="dimgray", ylabel="MACD hist")
        )

    hline_values = [entry, sl, tp]
    hline_colors = ["blue", "red", "green"]
    if exit_price is not None:
        hline_values.append(exit_price)
        hline_colors.append("purple")

    buf = io.BytesIO()
    mpf.plot(
        ohlc,
        type="candle",
        style="charles",
        volume=True,
        addplot=addplots if addplots else None,
        hlines=dict(
            hlines=hline_values,
            colors=hline_colors,
            linestyle="--",
            linewidths=0.8,
        ),
        savefig=dict(fname=buf, dpi=120, bbox_inches="tight"),
    )
    buf.seek(0)
    return buf.read()
