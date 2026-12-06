"""Tests for bench/lib/features.py (PROTOCOL.md section 5). Uses only the development fixture and synthetic frames."""
import time
from collections import Counter

import numpy as np
import pandas as pd
import pytest

from bench.lib import features as F
from bench.lib.data import to_feature_lab_frame
from bench.lib import targets
from bench.tests.conftest import synthetic_daily


@pytest.fixture
def fl_gold(dev_gold):
    return to_feature_lab_frame(dev_gold, "XAUUSD")


def test_feature_lab_features_compute_on_dev_gold(fl_gold):
    t0 = time.time()
    out = F.feature_lab_features(fl_gold)
    dt = time.time() - t0
    print(f"\nF1 computed columns: {out.shape[1]}  runtime {dt:.2f}s")
    print("FAILED_FEATURES:", F.FAILED_FEATURES)
    const = [c for c in out.columns if out[c].nunique(dropna=True) <= 1]
    allnan = [c for c in out.columns if out[c].isna().all()]
    print("constant columns:", const)
    print("all-NaN columns:", allnan)
    assert F.FAILED_FEATURES == {}, F.FAILED_FEATURES
    assert out.index.equals(fl_gold.index)
    assert "hour" not in out.columns and "ny_rollover_window_flag" not in out.columns
    assert all(out[c].dtype == float for c in out.columns)
    assert out.shape[1] > 0


def test_f1_truncation(fl_gold):
    # A causality failure must FAIL the test (not xfail): report which features leak.
    bad = F.truncation_check(lambda d: F.feature_lab_features(d), fl_gold, n_points=40, warmup=1)
    names = sorted(Counter(c for _, c in bad))
    assert bad == [], f"truncation mismatch in F1 features: {names}"


def test_dr_features_truncation_and_semantics(dev_gold):
    dr = F.dr_features(dev_gold)
    assert list(dr.columns) == ["dr_dir", "dr_ev_ms", "dr_ev_flip", "dr_bars_since_event", "dr_last_disp"]
    assert set(np.unique(dr["dr_dir"])) <= {-1.0, 0.0, 1.0}
    assert set(np.unique(dr["dr_ev_ms"])) <= {0.0, 1.0}
    assert set(np.unique(dr["dr_ev_flip"])) <= {0.0, 1.0}
    assert (dr["dr_ev_ms"] * dr["dr_ev_flip"]).sum() == 0          # one event type per bar
    first = int(np.flatnonzero((dr["dr_ev_ms"] + dr["dr_ev_flip"]).to_numpy())[0])
    assert dr["dr_bars_since_event"].iloc[:first].isna().all()
    assert dr["dr_last_disp"].iloc[:first].isna().all()
    assert dr["dr_bars_since_event"].iloc[first] == 0
    assert F.truncation_check(F.dr_features, dev_gold, n_points=25) == []


def test_dr_features_on_synthetic(daily):
    dr = F.dr_features(daily)
    assert len(dr) == len(daily) and dr.index.equals(daily.index)
    assert F.truncation_check(F.dr_features, daily, n_points=25, warmup=30) == []


def test_dr_last_disp_matches_engine_causal_definition(dev_gold):
    """dr_last_disp must be the engine's displacement (dr_structure._displacement_at slack=1 + r.disp size test)
    restricted to bars known at the close of the event. Reference built here from the engine's own pieces."""
    import drfast
    from drlib import dr_entry
    df = dev_gold
    feat = F.dr_features(df)
    state, res = drfast.causal_state(df[["open", "high", "low", "close"]])
    imbs = {(im.idx, im.direction): im for im in dr_entry.find_imbalances(df[["open", "high", "low", "close"]], 0.0)}
    H, L = df["high"].to_numpy(), df["low"].to_numpy()
    rng_mean = pd.Series(H - L).rolling(20, min_periods=1).mean().to_numpy()
    ranges = {int(r.event_idx): r for r in res.ranges if r.event_idx is not None and r.born_reason != "swing"}
    ev_bars = np.flatnonzero(state["dr_event"].to_numpy())
    assert len(ev_bars) > 0
    for i in ev_bars:
        r = ranges[int(i)]
        thr = 0.5 * rng_mean[i]
        want = r.direction
        ok_r = r.disp is not None and (r.disp.upper - r.disp.lower) >= thr
        im = imbs.get((i - 1, want))           # centred at i-1: confirmed at i, zone from bars i-2..i
        ok_prev = im is not None and (im.upper - im.lower) >= thr
        assert feat["dr_last_disp"].iloc[i] == float(ok_r or ok_prev), f"bar {i}"
    # feature can only be 1 where the engine's full (non-causal) test is also 1
    from drlib import dr_structure as S
    dr = dr_entry.compute_dealing_ranges(df[["open", "high", "low", "close"]], swing_window=2, min_fvg=0.0)
    eng = {e.idx: e.had_displacement for e in S.score_reversal_events(df, dr, swing_window=2, min_fvg=0.0)}
    for i in ev_bars:
        if feat["dr_last_disp"].iloc[i] == 1.0:
            assert eng[int(i)] is True, f"bar {i}: causal flag 1 but engine flag 0"
    # regression: a flip whose only displacement candidate is the imbalance centred at i-2 (outside the engine window)
    # must get dr_last_disp 0. On the development gold frame that is bar 947. F3: the check is now also run on every
    # such event of whichever frame is loaded, and the frame must contain at least one such flip.
    i2_only = []
    for i in ev_bars:
        r = ranges[int(i)]
        thr = 0.5 * rng_mean[i]
        ok_r = r.disp is not None and (r.disp.upper - r.disp.lower) >= thr
        im1, im2 = imbs.get((i - 1, r.direction)), imbs.get((i - 2, r.direction))
        ok_prev = im1 is not None and (im1.upper - im1.lower) >= thr
        if im2 is not None and (im2.upper - im2.lower) >= thr and not ok_r and not ok_prev:
            i2_only.append(int(i))
            assert feat["dr_last_disp"].iloc[i] == 0.0, f"bar {i}: i-2 imbalance leaked into dr_last_disp"
    assert any(feat["dr_ev_flip"].iloc[i] == 1.0 for i in i2_only), "fixture has no i-2-only flip to test"
    if df.attrs.get("source") == "dev_xauusd_D1":
        assert 947 in i2_only and feat["dr_ev_flip"].iloc[947] == 1.0
        assert feat["dr_last_disp"].iloc[947] == 0.0


def test_har_truncation(dev_gold):
    assert F.truncation_check(F.har_features, dev_gold, n_points=25) == []


def test_truncation_check_catches_leak_in_early_rows(daily):
    """A leak confined to rows 1..59 must be seen: cuts start at warmup=1 and all cuts are tried."""
    n = len(daily)

    def early_leak(d):
        close = d["close"].to_numpy()
        out = close.copy()
        for k in range(1, min(60, len(d) - 1)):
            out[k] = close[k + 1]                # uses tomorrow's close for rows 1..59
        return pd.DataFrame({"a": out}, index=d.index)

    assert len(F.truncation_check(early_leak, daily, n_points=10**6, warmup=1)) > 0
    assert F.truncation_check(early_leak, daily, n_points=10**6, warmup=60) == []   # the old default missed it


def test_truncation_check_never_cuts_last_row(daily):
    """The last row's prefix is the full frame, so it is excluded; a function identical on prefixes passes."""
    n = len(daily)
    seen = []

    def spy(d):
        seen.append(len(d))
        return pd.DataFrame({"a": d["close"].to_numpy()}, index=d.index)

    assert F.truncation_check(spy, daily, n_points=10**6, warmup=1) == []
    assert max(seen) == n and seen.count(n) == 1          # only the reference call sees the full frame
    assert min(seen) == 2                                 # first cut is row 1 (prefix of length 2)


def test_har_matches_numpy(dev_gold):
    har = F.har_features(dev_gold)
    h, l = dev_gold["high"].to_numpy(), dev_gold["low"].to_numpy()
    pv = np.log(h / l) ** 2 / (4 * np.log(2))
    for i in (21, 100, 700, len(dev_gold) - 1):
        for w, col in ((1, "har1"), (5, "har5"), (22, "har22")):
            expected = np.log(max(pv[i - w + 1: i + 1].mean(), 1e-12))
            assert har[col].iloc[i] == pytest.approx(expected, rel=1e-12, abs=1e-12)
    assert har["har22"].iloc[:21].isna().all() and har["har22"].iloc[21:].notna().all()
    assert har["har1"].notna().all()


def test_har_matches_targets_parkinson(dev_gold):
    pv = targets.parkinson_var(dev_gold).to_numpy()
    har = F.har_features(dev_gold)
    assert har["har5"].iloc[10] == pytest.approx(np.log(pv[6:11].mean()), rel=1e-12)


def test_floor_deterministic():
    a = F.floor_features(100, seed=0)
    b = F.floor_features(100, seed=0)
    c = F.floor_features(100, seed=1)
    assert a.shape == (100, 20)
    assert list(a.columns) == [f"noise_{j:02d}" for j in range(20)]
    pd.testing.assert_frame_equal(a, b)
    assert not np.allclose(a.to_numpy(), c.to_numpy())


def test_truncation_check_detects_future_leak(daily):
    leak = lambda d: pd.DataFrame({"a": d["close"].shift(-1)})
    assert len(F.truncation_check(leak, daily, n_points=25)) > 0
    causal = lambda d: pd.DataFrame({"a": d["close"].rolling(5).mean()})
    assert F.truncation_check(causal, daily, n_points=25) == []


def test_feature_lab_failure_recording(tmp_path, daily):
    fl = to_feature_lab_frame(daily, "TEST")
    good = tmp_path / "good.py"
    good.write_text('META = {"name": "good_ret1", "kind": "continuous", "warmup": 1, "seed": None}\n'
                    'def compute(df):\n    return df["close"].pct_change()\n', encoding="utf-8")
    boom = tmp_path / "boom.py"
    boom.write_text('META = {"name": "boom", "kind": "continuous", "warmup": 0, "seed": None}\n'
                    'def compute(df):\n    raise RuntimeError("kaput")\n', encoding="utf-8")
    hour = tmp_path / "hour.py"
    hour.write_text('META = {"name": "hour", "kind": "categorical", "warmup": 0, "seed": None}\n'
                    'def compute(df):\n    return df["ts"].dt.hour * 1.0\n', encoding="utf-8")
    (tmp_path / "failed").mkdir()
    (tmp_path / "failed" / "old.py").write_text("raise SystemExit('must not be loaded')\n", encoding="utf-8")
    out = F.feature_lab_features(fl, features_dir=str(tmp_path))
    assert list(out.columns) == ["good_ret1"]
    assert "kaput" in F.FAILED_FEATURES["boom"]
    assert "hour" not in F.FAILED_FEATURES and "hour" not in out.columns
    assert "old" not in F.FAILED_FEATURES
