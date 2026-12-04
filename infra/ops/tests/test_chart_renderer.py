import numpy as np
import pandas as pd

import chart_renderer


def _synthetic_candles(n: int = 100) -> pd.DataFrame:
    times = pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")
    rng = np.random.default_rng(42)
    close = 2400 + np.cumsum(rng.normal(0, 1, n))
    high = close + rng.uniform(0.1, 1.0, n)
    low = close - rng.uniform(0.1, 1.0, n)
    open_ = close + rng.normal(0, 0.3, n)
    volume = rng.integers(100, 1000, n)
    return pd.DataFrame({
        "time": times, "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })


def test_render_chart_returns_valid_png_bytes():
    df = _synthetic_candles()
    result = chart_renderer.render_chart(df, entry=2400.0, sl=2395.0, tp=2410.0, digits=2)
    assert result.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(result) > 1000


def test_render_chart_with_exit_price_draws_hline(monkeypatch):
    df = _synthetic_candles()
    exit_price = float(df["close"].iloc[-1])

    # Spy on chart_renderer's own call to mpf.plot instead of reconstructing
    # a second, independent call. This is the only way to prove that
    # render_chart itself puts exit_price into the hlines it builds --
    # a hand-reconstructed parallel call would pass even if render_chart's
    # exit_price handling silently regressed.
    captured = {}

    def fake_plot(*args, **kwargs):
        captured["kwargs"] = kwargs
        # render_chart writes the figure via savefig=dict(fname=buf, ...)
        # as part of the mpf.plot() call itself, then does buf.seek(0) /
        # buf.read() afterward. Since mpf.plot is replaced, nothing writes
        # to that buffer unless we do it here.
        buf = kwargs["savefig"]["fname"]
        buf.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    monkeypatch.setattr(chart_renderer.mpf, "plot", fake_plot)

    result = chart_renderer.render_chart(
        df, entry=2400.0, sl=2395.0, tp=2410.0, digits=2,
        exit_price=exit_price,
    )
    assert result.startswith(b"\x89PNG\r\n\x1a\n")

    hlines_kwarg = captured["kwargs"]["hlines"]
    assert hlines_kwarg["hlines"][:3] == [2400.0, 2395.0, 2410.0]
    assert hlines_kwarg["colors"][:3] == ["blue", "red", "green"]
    # The exit line must be present as the 4th hline, with a distinct
    # color from entry/SL/TP so it's visually distinguishable.
    assert hlines_kwarg["hlines"][-1] == exit_price
    assert hlines_kwarg["colors"][-1] == "purple"
    assert hlines_kwarg["colors"][-1] not in hlines_kwarg["colors"][:3]
