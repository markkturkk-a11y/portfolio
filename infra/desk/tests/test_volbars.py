"""Offline tests for information-driven bars (López de Prado)."""
import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_volume_bar_closes_on_threshold():
    """A bar closes when the accumulated volume crosses the threshold."""
    from volbars import aggregate
    ts = np.array([1, 2, 3, 4, 5]) * 60000
    o = np.array([10., 11, 12, 13, 14])
    h = np.array([10.5, 11.5, 12.5, 13.5, 14.5])
    l = np.array([9.5, 10.5, 11.5, 12.5, 13.5])
    c = np.array([11., 12, 13, 14, 15])
    vol = np.array([3., 3, 3, 3, 3])       # threshold 5 -> bar closes on the 2nd bar (6>=5)
    bars = aggregate(ts, o, h, l, c, vol, threshold=5.0, unit="volume")
    # first bar: minute candles 0-1 (volume 6>=5), open 10, close 12
    assert bars["open"][0] == 10.0
    assert bars["close"][0] == 12.0
    assert bars["high"][0] == 11.5
    assert bars["low"][0] == 9.5
    assert bars["vol"][0] == 6.0


def test_ohlc_correct_across_merged_bars():
    from volbars import aggregate
    ts = np.arange(1, 4) * 60000
    o = np.array([10., 20, 5]); h = np.array([15., 25, 8])
    l = np.array([8., 18, 3]); c = np.array([12., 22, 6])
    vol = np.array([10., 10, 10])
    bars = aggregate(ts, o, h, l, c, vol, threshold=25.0, unit="volume")
    # all three minute candles in one bar (30>=25)
    assert bars["open"][0] == 10.0 and bars["close"][0] == 6.0
    assert bars["high"][0] == 25.0 and bars["low"][0] == 3.0


def test_dollar_bars_use_turnover():
    """A dollar bar accumulates turnover (price*volume), not units."""
    from volbars import aggregate
    ts = np.arange(1, 4) * 60000
    o = h = l = c = np.array([100., 100, 100])
    vol = np.array([1., 1, 1])             # turnover 100/minute
    bars = aggregate(ts, o, h, l, c, vol, threshold=150.0, unit="dollar")
    # 100+100=200>=150 -> first bar at the 2nd minute candle
    assert bars["n_src"][0] == 2


def test_no_lookahead_bar_uses_only_its_source():
    """A bar must not capture future minute candles beyond the threshold."""
    from volbars import aggregate
    ts = np.arange(1, 6) * 60000
    o = h = l = c = np.arange(1, 6, dtype=float)
    vol = np.array([5., 5, 5, 5, 5])
    bars = aggregate(ts, o, h, l, c, vol, threshold=5.0, unit="volume")
    # each bar = exactly 1 minute candle (5>=5)
    assert list(bars["n_src"]) == [1, 1, 1, 1, 1]
    assert list(bars["close"]) == [1, 2, 3, 4, 5]


def test_excess_kurtosis_helper():
    """Non-normality measure: excess kurtosis. ~0 for a normal distribution,
    well above 0 for fat tails. Needed to compare time vs dollar bars."""
    from volbars import excess_kurtosis
    rng = np.random.default_rng(0)
    g = rng.normal(0, 1, 100000)
    assert abs(excess_kurtosis(g)) < 0.1
    # mixture -> heavy tails
    fat = np.concatenate([rng.normal(0, 1, 95000), rng.normal(0, 8, 5000)])
    assert excess_kurtosis(fat) > 1.0
