"""Renders an mplfinance chart + uploads it to S3.

Fetches the last N bars via MT5 RPyC (for live), or returns a text placeholder
(when MT5 is unavailable — on a dev machine, in tests). Uses the existing
`reporting/chart.py::render_trade_chart`.
"""

from __future__ import annotations

import io
import logging
import tempfile
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

_TF_MINUTES = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
}


def _mt5_tf_constant(tf: str):
    """Resolves the MT5 TIMEFRAME_* constant. Lazy import."""
    import MetaTrader5 as mt5

    mapping = {
        "M1": mt5.TIMEFRAME_M1,
        "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1,
        "H4": mt5.TIMEFRAME_H4,
        "D1": mt5.TIMEFRAME_D1,
    }
    return mapping[tf]


class ChartRenderer:
    """Renders a chart for an event: fetches the last ~100 bars, adds markers, uploads to S3.

    If MT5/RPyC is unavailable, writes a text placeholder and continues (E2E is not blocked).
    """

    def __init__(self, s3_client, mt5_client_factory=None, bucket: str = "algotrading-platform", bars: int = 100):
        self._s3 = s3_client
        self._bucket = bucket
        self._bars = bars
        self._mt5_factory = mt5_client_factory  # () -> MT5Client | None

    # ---- public render hooks ----
    async def render_for_prediction(self, run_id, prediction_id, symbol, features, timeframe: str = "M5"):
        png = self._try_render(symbol, timeframe, title=f"{symbol} prediction", markers=[], sl=None, tp=None)
        return await self._publish(png, run_id, "prediction", str(prediction_id))

    async def render_for_order(self, run_id, order_id, symbol, side, entry, sl, tp, timeframe: str = "M5"):
        from algotrading_platform.reporting.chart import TradeMarker

        markers = [TradeMarker(ts=datetime.now(UTC), price=float(entry), side=side, kind="entry")] if entry else []
        png = self._try_render(symbol, timeframe, title=f"{symbol} {side.upper()} entry", markers=markers, sl=sl, tp=tp)
        return await self._publish(png, run_id, "order_open", str(order_id))

    async def render_for_close(self, run_id, close_id, symbol, entry, exit_price, pnl_usd, side: str = "?", timeframe: str = "M5"):
        from algotrading_platform.reporting.chart import TradeMarker

        markers = []
        now = datetime.now(UTC)
        if entry:
            markers.append(TradeMarker(ts=now, price=float(entry), side=side, kind="entry"))
        if exit_price:
            markers.append(TradeMarker(ts=now, price=float(exit_price), side=side, kind="exit"))
        sign = "+" if (pnl_usd or 0) >= 0 else ""
        title = f"{symbol} CLOSE  P&L {sign}${pnl_usd:.2f}"
        png = self._try_render(symbol, timeframe, title=title, markers=markers, sl=None, tp=None)
        return await self._publish(png, run_id, "order_close", str(close_id))

    # ---- internals ----
    def _try_render(self, symbol: str, timeframe: str, *, title: str, markers, sl, tp) -> bytes:
        bars_df = self._fetch_bars(symbol, timeframe)
        if bars_df is None:
            return _placeholder_png(title)
        try:
            from algotrading_platform.reporting.chart import render_trade_chart

            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                out_path = Path(tf.name)
            render_trade_chart(
                bars_df,
                out_path=out_path,
                title=title,
                markers=markers,
                sl=sl,
                tp=tp,
            )
            data = out_path.read_bytes()
            try:
                out_path.unlink()
            except Exception:
                pass
            return data
        except Exception as e:
            log.warning("mplfinance render failed: %s — using placeholder", e)
            return _placeholder_png(title)

    def _fetch_bars(self, symbol: str, timeframe: str):
        """Fetches ~N bars via MT5 RPyC. Returns a DataFrame for render_trade_chart or None."""
        if self._mt5_factory is None:
            return None
        try:
            import pandas as pd

            client = self._mt5_factory()
            if client is None:
                return None
            api = client.api
            tf_const = _mt5_tf_constant(timeframe)
            mt5_symbol = symbol.replace("/", "")
            rates = api.copy_rates_from_pos(mt5_symbol, tf_const, 0, self._bars)
            if rates is None or len(rates) == 0:
                log.warning("MT5 returned no bars for %s/%s", mt5_symbol, timeframe)
                return None
            df = pd.DataFrame(rates)
            df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
            df = df.set_index("time")
            df = df.rename(columns={"tick_volume": "volume"})
            return df[["open", "high", "low", "close", "volume"]]
        except Exception as e:
            log.warning("MT5 fetch_bars failed: %s", e)
            return None

    async def _publish(self, png_bytes: bytes, run_id, event_type: str, entity_id: str) -> tuple[bytes, str]:
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        uri = f"s3://{self._bucket}/charts/{run_id}/{event_type}_{entity_id[:8]}_{ts}.png"
        try:
            self._s3.upload_fileobj(io.BytesIO(png_bytes), uri, content_type="image/png")
        except Exception as e:
            log.warning("S3 upload failed (chart): %s", e)
            uri = ""
        return png_bytes, uri


def _placeholder_png(text: str) -> bytes:
    """Text PNG. Use when MT5 is unavailable."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(8, 4))
        ax.text(0.5, 0.5, text, ha="center", va="center", fontsize=14)
        ax.axis("off")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=80)
        plt.close(fig)
        return buf.getvalue()
    except Exception:
        return (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x00\x00\x00\x00:~\x9bU\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
            b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
