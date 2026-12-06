"""Shared builders for synthetic frames whose right answers are known."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


def frames_from_path(price: np.ndarray, bar_seconds: int, path_seconds: int,
                     start: str = "2024-01-01", wiggle: float = 0.0, seed: int = 0):
    """Entry bars of ``bar_seconds`` aggregated from path bars of ``path_seconds``.

    ``price`` gives one close per path bar. Every path bar opens at the previous
    close, so entry bars are exactly the aggregation of their path bars.
    """
    rng = np.random.default_rng(seed)
    per = bar_seconds // path_seconds
    n = (len(price) // per) * per
    c = np.asarray(price[:n], dtype=float)
    o = np.concatenate([[c[0]], c[:-1]])
    w = np.abs(rng.normal(0, wiggle, n)) if wiggle else np.zeros(n)
    h = np.maximum(o, c) + w
    lo = np.minimum(o, c) - w
    t0 = pd.Timestamp(start, tz="UTC")
    pts = t0 + pd.to_timedelta(np.arange(n) * path_seconds, unit="s")
    path = pd.DataFrame({"ts": pts, "open": o, "high": h, "low": lo, "close": c,
                         "volume": np.ones(n)})
    g = np.arange(n) // per
    entry = pd.DataFrame({
        "ts": t0 + pd.to_timedelta(np.unique(g) * bar_seconds, unit="s"),
        "open": path.groupby(g)["open"].first().to_numpy(),
        "high": path.groupby(g)["high"].max().to_numpy(),
        "low": path.groupby(g)["low"].min().to_numpy(),
        "close": path.groupby(g)["close"].last().to_numpy(),
        "volume": path.groupby(g)["volume"].sum().to_numpy()})
    return entry, path


def random_walk(n: int, seed: int = 0, sigma: float = 0.001, vol_rho: float = 0.0,
                per: int = 12) -> np.ndarray:
    """Geometric walk; ``vol_rho`` > 0 adds volatility clustering per block of
    ``per`` steps (one entry bar)."""
    rng = np.random.default_rng(seed)
    nb = n // per + 1
    lv = np.zeros(nb)
    e = rng.normal(0, 0.5, nb)
    for b in range(1, nb):
        lv[b] = vol_rho * lv[b - 1] + np.sqrt(1 - vol_rho ** 2) * e[b]
    vol = np.repeat(np.exp(lv), per)[:n]
    return 100.0 * np.exp(np.cumsum(rng.normal(0, sigma, n) * vol))


@pytest.fixture
def build():
    return frames_from_path
