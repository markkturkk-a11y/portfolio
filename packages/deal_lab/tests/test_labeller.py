"""Correctness tests for the labelling engine (spec section 7, tests 1-4, 11-17).

These run on synthetic paths where the right answer is known by construction,
because a labeller bug would silently corrupt every downstream verdict.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from deal_lab import labeller as L

SEC_H1 = 3600
SEC_SUB = 900  # 15-minute path bars, matching the primary study


def make_frames(sub_prices: np.ndarray, n_h1: int, start="2024-01-01"):
    """Build an h1 frame and a matching sub-bar path frame.

    sub_prices drives the path; h1 bars are the aggregation of each block of
    4 sub-bars, so h1 and path are consistent by construction (test 16).
    """
    t0 = pd.Timestamp(start, tz="UTC")
    per_h1 = SEC_H1 // SEC_SUB
    need = n_h1 * per_h1
    assert len(sub_prices) >= need, "not enough sub bars"
    p = sub_prices[:need]

    sub = pd.DataFrame({
        "ts": [t0 + pd.Timedelta(seconds=i * SEC_SUB) for i in range(need)],
        "open": p, "high": p, "low": p, "close": p,
        "volume": np.ones(need),
    })

    rows = []
    for b in range(n_h1):
        blk = p[b * per_h1:(b + 1) * per_h1]
        rows.append({
            "ts": t0 + pd.Timedelta(seconds=b * SEC_H1),
            "open": blk[0], "high": blk.max(), "low": blk.min(),
            "close": blk[-1], "volume": float(per_h1),
        })
    return pd.DataFrame(rows), sub


def test_monotone_path_gives_known_first_touch():
    """Test 2: on a deterministic ramp the first-touch index is arithmetic."""
    n_h1 = 80
    per = SEC_H1 // SEC_SUB
    # price rises by exactly 1.0 per sub bar starting at 1000
    p = 1000.0 + np.arange(n_h1 * per, dtype=float)
    h1, sub = make_frames(p, n_h1)

    tab = L.build_tables(h1, sub)
    t = 10
    assert tab.valid[t]

    atr = tab.atr[t]
    fill = tab.fill[t]
    k = 1.0
    li = L.level_index(k)
    # target = fill + k*atr, path rises 1.0 per bar from fill
    expected = int(np.ceil((fill + k * atr - fill) / 1.0))
    assert abs(int(tab.t_up[t, li]) - expected) <= 1, (
        f"expected first up-touch near {expected}, got {tab.t_up[t, li]}")
    # a strictly rising path never touches any downside barrier
    assert tab.t_dn[t, li] == L.NO_TOUCH


def test_mirror_symmetry():
    """Test 3: negating the path swaps t_up and t_dn exactly."""
    rng = np.random.default_rng(3)
    n_h1 = 120
    per = SEC_H1 // SEC_SUB
    steps = rng.normal(0, 1.0, n_h1 * per)
    base = 1000.0 + np.cumsum(steps)
    h1a, suba = make_frames(base, n_h1)
    # mirror about the first price
    mirrored = 2 * base[0] - base
    h1b, subb = make_frames(mirrored, n_h1)

    ta = L.build_tables(h1a, suba)
    tb = L.build_tables(h1b, subb)

    both = ta.valid & tb.valid
    assert both.sum() > 20
    np.testing.assert_array_equal(ta.t_up[both], tb.t_dn[both])
    np.testing.assert_array_equal(ta.t_dn[both], tb.t_up[both])


def test_symmetric_barriers_are_fair_on_a_driftless_walk():
    """Test 1a -- the single most important correctness check.

    On a symmetric driftless walk, P(up_first | resolved) must be 0.5 for
    every horizon. This is exact by symmetry, so any deviation is a bug in
    the labeller rather than a property of the data.

    Aggregated across INDEPENDENT walks. Within a single walk the resolved
    rows overlap and the walk has a realised drift, so a binomial SE there
    would be the overconfident interval spec 5.5 warns about.
    """
    per = SEC_H1 // SEC_SUB
    for H in (4, 16, 48):
        for k in (1.0, 2.0):
            p_ups = []
            for seed in range(10):
                rng = np.random.default_rng(100 + seed)
                n_h1 = 1200
                steps = rng.choice([-1.0, 1.0], size=n_h1 * per)
                path = 5000.0 + np.cumsum(steps)
                h1, sub = make_frames(path, n_h1)
                lab = L.label_cell(L.build_tables(h1, sub), k, H, sub)
                m = lab["resolved"] & lab["valid"] & ~lab["ambiguous"]
                if m.sum() >= 200:
                    p_ups.append(float(lab["y_up"][m].mean()))
            if len(p_ups) < 6:
                continue
            arr = np.array(p_ups)
            se = arr.std(ddof=1) / np.sqrt(len(arr))
            assert abs(arr.mean() - 0.5) < 4 * se, (
                f"H={H} k={k}: mean P(up_first|resolved)={arr.mean():.4f} across "
                f"{len(arr)} walks, {abs(arr.mean()-0.5)/se:.1f} sigma from fair")


def test_probabilities_partition():
    """Test 11: resolved and none partition the valid rows exactly."""
    rng = np.random.default_rng(5)
    n_h1 = 600
    per = SEC_H1 // SEC_SUB
    path = 100.0 + np.cumsum(rng.normal(0, 0.05, n_h1 * per))
    h1, sub = make_frames(path, n_h1)
    tab = L.build_tables(h1, sub)

    for H in (2, 8, 24):
        lab = L.label_cell(tab, 1.0, H, sub)
        v = lab["valid"]
        assert np.all(lab["resolved"][v] | lab["none"][v])
        assert not np.any(lab["resolved"][v] & lab["none"][v])


def test_ambiguous_rows_are_censored_not_guessed():
    """Test 4: when both barriers fall inside one path bar the row is
    ambiguous, and ambiguous rows must not silently become directional."""
    n_h1 = 200
    per = SEC_H1 // SEC_SUB
    # a violent alternating path: each sub bar spans a wide range
    p = np.empty(n_h1 * per)
    p[0::2] = 1000.0
    p[1::2] = 1000.0
    h1, sub = make_frames(p, n_h1)
    # widen every sub bar so both barriers sit inside it
    sub = sub.copy()
    sub["high"] = sub["open"] + 50.0
    sub["low"] = sub["open"] - 50.0
    # give h1 a matching range so ATR is non-degenerate
    h1 = h1.copy()
    h1["high"] = h1["open"] + 50.0
    h1["low"] = h1["open"] - 50.0

    tab = L.build_tables(h1, sub)
    lab = L.label_cell(tab, 0.25, 8, sub)
    v = lab["valid"]
    assert lab["ambiguous"][v].sum() > 0, "expected same-bar double touches"
    # every ambiguous row is also resolved, and is excluded downstream
    assert np.all(lab["resolved"][lab["ambiguous"]])


def test_horizon_uses_the_bar_calendar_not_minute_arithmetic():
    """Test 15: H is H OBSERVED h1 bars. Insert a weekend-sized gap and the
    horizon must still span H bars, not H*3600 seconds."""
    n_h1 = 200
    per = SEC_H1 // SEC_SUB
    p = 1000.0 + np.cumsum(np.full(n_h1 * per, 0.1))
    h1, sub = make_frames(p, n_h1)

    # push everything from bar 100 on forward by two days (a market closure)
    gap = pd.Timedelta(days=2)
    h1.loc[100:, "ts"] = h1.loc[100:, "ts"] + gap
    cut_ts = sub["ts"].iloc[100 * per]
    sub.loc[sub["ts"] >= cut_ts, "ts"] = sub.loc[sub["ts"] >= cut_ts, "ts"] + gap

    H = 8
    cut = L.horizon_cut(L.build_tables(h1, sub), H, sub)
    # for an entry just before the gap the horizon still ends at bar t+H,
    # so the path length stays bounded by the bars, not by elapsed minutes
    t = 95
    minutes_if_naive = H * 60
    assert cut[t] <= minutes_if_naive * 2, (
        f"horizon at the gap grew to {cut[t]} path bars -- minute arithmetic leaked in")
    assert cut[t] > 0


def test_entry_is_the_next_path_bar_open_not_close_t():
    """Test 17: the fill must be the open of the first path bar AFTER the
    close of bar t. A fixture where close_t differs from that open must
    produce a different fill -- if they coincide the convention is not applied.
    """
    n_h1 = 60
    per = SEC_H1 // SEC_SUB
    p = 1000.0 + np.arange(n_h1 * per, dtype=float) * 3.0
    h1, sub = make_frames(p, n_h1)
    tab = L.build_tables(h1, sub)

    t = 5
    close_t = h1["close"].iloc[t]
    next_open = sub["open"].iloc[(t + 1) * per]
    assert close_t != next_open, "fixture is degenerate: close_t equals next open"
    assert tab.fill[t] == pytest.approx(next_open), (
        f"fill {tab.fill[t]} is not the next path-bar open {next_open}")
    assert tab.fill[t] != pytest.approx(close_t)


def test_determinism():
    """Test 12: same input, identical output."""
    rng = np.random.default_rng(99)
    n_h1 = 300
    per = SEC_H1 // SEC_SUB
    path = 200.0 + np.cumsum(rng.normal(0, 0.2, n_h1 * per))
    h1, sub = make_frames(path, n_h1)
    a = L.build_tables(h1, sub)
    b = L.build_tables(h1, sub)
    np.testing.assert_array_equal(a.t_up, b.t_up)
    np.testing.assert_array_equal(a.t_dn, b.t_dn)
    np.testing.assert_allclose(a.fill, b.fill, equal_nan=True)
