import numpy as np
from bench.lib import stats


def test_bh_known():
    p = [0.01, 0.04, 0.03, 0.2, np.nan]          # thresholds .0125 .025 .0375 .05 -> only 0.01
    assert stats.bh(p, 0.05).tolist() == [True, False, False, False, False]
    assert stats.bh([0.01, 0.02, 0.03, 0.04], 0.05).all()   # step-up: all pass


def test_spearman_and_ic():
    rng = np.random.default_rng(1)
    x = rng.standard_normal(2000); y = x + rng.standard_normal(2000)
    assert 0.5 < stats.spearman(x, y) < 0.8
    import pandas as pd
    d = pd.bdate_range("2000-01-03", periods=2000)
    s = stats.ic_summary(d, x, y)
    assert s["ic_t"] > 5 and s["n_years"] >= 7


def test_dm_detects_better_model():
    rng = np.random.default_rng(2)
    base = rng.random(3000) + 0.1; model = base - 0.05 + 0.01 * rng.standard_normal(3000)
    assert stats.diebold_mariano(base, model, 5)["p_one_sided"] < 0.01
    assert stats.diebold_mariano(model, base, 5)["p_one_sided"] > 0.99


def test_dsr_noise_is_not_significant():
    rng = np.random.default_rng(3)
    trials = rng.standard_normal((50, 2500)) * 0.01
    srs = trials.mean(1) / trials.std(1, ddof=1)
    best = trials[np.argmax(srs)]
    assert stats.probabilistic_sr(best, 0.0) > stats.deflated_sr(best, srs)
    assert stats.deflated_sr(best, srs) < 0.95


def test_auc_and_two_prop():
    assert stats.auc([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1]) == 1.0
    assert stats.two_prop_test(24, 100, 3, 100)["p_one_sided"] < 0.001
