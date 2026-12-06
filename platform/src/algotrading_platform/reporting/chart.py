"""mplfinance-based chart renderer for trade events.

Renders the last N bars with markers for entry / exit and SL / TP lines.
Returns a PIL/file path so the runner can either upload to S3 or attach to a
Telegram message.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd


@dataclass
class TradeMarker:
    ts: datetime
    price: float
    side: str         # 'buy' | 'sell'
    kind: str         # 'entry' | 'exit'


def render_trade_chart(
    bars_df: pd.DataFrame,
    *,
    out_path: Path,
    title: str,
    markers: list[TradeMarker] | None = None,
    sl: float | None = None,
    tp: float | None = None,
) -> Path:
    """Save a candlestick PNG with entry/exit markers and SL/TP lines.

    bars_df must have columns: open, high, low, close, volume; DatetimeIndex (UTC).
    """
    import mplfinance as mpf

    out_path.parent.mkdir(parents=True, exist_ok=True)

    addplots = []
    if markers:
        # Build entry/exit overlay series aligned to the bars index
        idx = bars_df.index
        entry_y = pd.Series(index=idx, dtype="float64")
        exit_y = pd.Series(index=idx, dtype="float64")
        for m in markers:
            ts = pd.Timestamp(m.ts)
            # snap to the nearest bar
            try:
                pos = idx.get_indexer([ts], method="nearest")[0]
                if pos < 0:
                    continue
                if m.kind == "entry":
                    entry_y.iloc[pos] = m.price
                else:
                    exit_y.iloc[pos] = m.price
            except Exception:
                continue
        if entry_y.notna().any():
            addplots.append(mpf.make_addplot(entry_y, type="scatter", marker="^", markersize=80, color="lime"))
        if exit_y.notna().any():
            addplots.append(mpf.make_addplot(exit_y, type="scatter", marker="v", markersize=80, color="red"))

    hlines = {}
    if sl is not None or tp is not None:
        prices = []
        colors = []
        if sl is not None:
            prices.append(sl)
            colors.append("red")
        if tp is not None:
            prices.append(tp)
            colors.append("green")
        hlines = dict(hlines=prices, colors=colors, linestyle="--", linewidths=1)

    mpf.plot(
        bars_df,
        type="candle",
        style="charles",
        title=title,
        addplot=addplots,
        hlines=hlines if hlines else None,
        volume=False,
        figratio=(12, 6),
        figscale=1.0,
        savefig=dict(fname=str(out_path), dpi=110, bbox_inches="tight"),
    )
    return out_path
