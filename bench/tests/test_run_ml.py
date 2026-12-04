"""Fast checks for bench/run_ml.py (synthetic data only; never touches bench/data)."""
import numpy as np
import pandas as pd

from bench import run_common as rc
from bench import run_ml
from bench.lib import stats
from bench.tests.conftest import synthetic_daily


def test_shared_bootstrap_matches_stats_bootstrap_ci():
    rng = np.random.default_rng(3)
    a = 0.001 + 0.01 * rng.standard_normal(900)
    b = 0.0005 + 0.01 * rng.standard_normal(900)
    reps = 60
    idx = run_ml.boot_indices(len(a), reps)
    lo, hi = run_ml.sharpe_diff_ci(a, b, idx)
    lo2, hi2 = stats.bootstrap_ci(lambda x, y: stats.sharpe(x) - stats.sharpe(y), a, b,
                                  block=20, reps=reps, seed=0)
    assert abs(lo - lo2) < 1e-9 and abs(hi - hi2) < 1e-9


def test_fit_ladder_test_rows_only_and_expected_keys():
    df = synthetic_daily(n=1500, seed=1, drift=0.0)
    inp = {"X": None}
    from bench.lib import data, features, targets
    f1 = features.feature_lab_features(data.to_feature_lab_frame(df, "T"), features_dir=rc.FEATURES_DIR,
                                       exclude=rc.EXCLUDE)
    inp = {"X": pd.concat([f1, features.dr_features(df)], axis=1), "F3": features.har_features(df),
           "FLOOR": features.floor_features(len(df)), "logret": np.log(df["close"]).diff(),
           "targets": {}}
    for h in rc.HORIZONS:
        inp["targets"][("return", h)] = targets.fwd_logret(df, h)
        inp["targets"][("sign", h)] = targets.fwd_sign(df, h)
    for h in rc.VOL_HORIZONS:
        inp["targets"][("vol", h)] = targets.fwd_logvol(df, h)
    a = rc.Asset("T", 2004, "next_open", True, True)
    splits = run_ml.walk_forward(df, a)
    assert [s[0] for s in splits] == [2004, 2005]
    P, is_test = run_ml.fit_ladder(df, inp, splits)
    test_rows = np.flatnonzero(is_test)
    assert test_rows.min() == splits[0][2][0] and is_test.sum() == sum(len(s[2]) for s in splits)
    for key, arr in P.items():
        assert np.all(np.isnan(arr[~is_test])), key          # no predictions outside test rows
    assert ("sign", 5, "FL-M3") in P and ("return", 20, "M4") in P and ("vol", 5, "V0") in P
    # walk-forward rule: the last training row's label ends at least embargo (20) rows before the first test row
    assert splits[0][1].max() + max(rc.HORIZONS) + rc.EMBARGO < splits[0][2][0]


# ----------------------------------------------------------------- regression checks for the adversarial review
def _fake_result(name, post_n_rows, post_p=np.nan, post_years=0, chronos=True):
    ic = pd.DataFrame([{"asset": name, "task": "return", "model": "M5", "h": 5, "period": "post_release",
                        "n_rows": post_n_rows, "n_years": post_years, "ic_mean": 0.1 if post_n_rows else np.nan,
                        "ic_t": np.nan, "p_one_sided": post_p, "coverage": np.nan, "bh_sig_ic": False}])
    vol = pd.DataFrame([{"asset": name, "model": m, "h": h, "ic_mean": 0.5} for m in ("V0", "V2") for h in (5, 20)])
    cls = pd.DataFrame(columns=["asset", "model", "h", "bh_sig_dm", "mean_logloss_gain"])
    strat = pd.DataFrame([{"asset": name, "task": "return", "model": "M2", "h": 5, "kind": "LS", "cost_bp": 2.0,
                           "dsr": 0.1, "bh_sharpe": 0.5}])
    return {"ic": ic, "classif": cls, "vol": vol, "strat": strat, "chronos": chronos}


def test_h8_pass_is_not_vacuous_without_post_release_data():
    a = [rc.Asset("A", 2004, "next_open", True, True), rc.Asset("B", 2004, "next_open", True, True)]
    empty = run_ml.decide([_fake_result("A", 0), _fake_result("B", 0)], a)["H8"]
    assert empty["pass"] is None and empty["testable_post_release"] == [] and empty["note"]
    full = run_ml.decide([_fake_result("A", 300, post_p=0.5, post_years=2), _fake_result("B", 300, 0.5, 2)], a)["H8"]
    assert full["pass"] is True and len(full["testable_post_release"]) == 2


def test_partial_m5_coverage_is_skipped_and_full_coverage_is_required():
    df = synthetic_daily(n=400, seed=2, drift=0.0)
    a = rc.Asset("T", 2004, "next_open", True, True)
    test_idx = np.arange(100, 380)
    rng = np.random.default_rng(5)
    base = rng.standard_normal(len(df))
    m5 = np.full(len(df), np.nan)
    m5[100:200] = base[100:200]                       # only half the evaluated rows have a Chronos forecast
    P = {("return", 5, "M2"): base.copy(), ("return", 5, "M5"): m5}
    strat, n_var, skipped = run_ml.strategy_table(P, df, test_idx, a, reps=20)
    assert skipped == ["return:M5:h5"] and "M5" not in set(strat["model"]) and n_var == 2
    P_bad = {("return", 5, "M2"): np.where(np.arange(len(df)) == 150, np.nan, base)}
    try:
        run_ml.strategy_table(P_bad, df, test_idx, a, reps=20)
    except ValueError:
        pass
    else:
        raise AssertionError("traded non-M5 model with missing rows must raise, not flat-fill")


def test_identical_positions_are_one_trial():
    df = synthetic_daily(n=400, seed=3, drift=0.0)
    a = rc.Asset("T", 2004, "next_open", True, True)
    test_idx = np.arange(100, 380)
    f = np.random.default_rng(6).standard_normal(len(df))
    P = {("return", 1, "M1b"): f.copy(), ("return", 5, "M1b"): f.copy(), ("return", 5, "M2"): -f}
    strat, n_var, _ = run_ml.strategy_table(P, df, test_idx, a, reps=20)
    s2 = strat[strat.cost_bp == 2]
    assert n_var == 4                                  # M1b (LS, LF) once, M2 (LS, LF): M2 is -f, so distinct
    assert int(s2["counted_trial"].sum()) == 4 and len(s2) == 6
    dup = s2[(s2.model == "M1b") & (s2.h == 5)]
    assert not dup["counted_trial"].any() and np.allclose(dup["dsr"], s2[(s2.model == "M1b") & (s2.h == 1)]["dsr"])


def test_pooled_ic_ci_brackets_the_point_estimate():
    rng = np.random.default_rng(7)
    t = rng.standard_normal(800)
    p = 0.3 * t + rng.standard_normal(800)
    p[:5] = np.nan                                     # non-finite rows are dropped before resampling
    lo, hi = run_ml.spearman_ci(p, t, reps=100)
    point = stats.spearman(p, t)
    assert lo < point < hi and hi - lo < 0.2


def test_hmm_forward_filter_passes_truncation_guard():
    df = synthetic_daily(n=1200, seed=4, drift=0.0)
    assert run_ml.hmm_guard(df, n_points=15, warmup=300) == 0
