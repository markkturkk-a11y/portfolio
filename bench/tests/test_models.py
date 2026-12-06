"""Tests for bench/lib/models.py. Synthetic data only (never bench/data/)."""
import numpy as np
import pandas as pd
import pytest

from bench.lib import models, stats


def _planted(n, seed, k=3, beta=0.3):
    rng = np.random.default_rng(seed)
    X = pd.DataFrame(rng.standard_normal((n, k)), columns=[f"x{i}" for i in range(k)])
    y = beta * X["x0"].to_numpy() + rng.standard_normal(n)
    return X, y


def test_rule_forecasts_values(daily):
    c = daily["close"].to_numpy()
    f = models.rule_forecasts(daily, h=5)
    assert list(f.columns) == ["m1a", "m1b", "m1c"]
    assert f["m1a"].iloc[:5].isna().all() and np.isfinite(f["m1a"].iloc[5])
    assert f["m1a"].iloc[10] == np.sign(np.log(c[10] / c[5]))
    assert np.isclose(f["m1b"].iloc[10], -np.log(c[10] / c[5]))
    assert f["m1c"].iloc[:252].isna().all() and np.isfinite(f["m1c"].iloc[252])
    assert f["m1c"].iloc[300] == np.sign(np.log(c[279] / c[48]))


def test_rule_forecasts_truncation(daily):
    full = models.rule_forecasts(daily, h=5)
    rng = np.random.default_rng(0)
    for t in rng.integers(0, len(daily), 20):
        part = models.rule_forecasts(daily.iloc[: t + 1], h=5).iloc[-1]
        np.testing.assert_array_equal(part.to_numpy(float), full.iloc[t].to_numpy(float))


def test_planted_signal_detected():
    Xtr, ytr = _planted(3000, seed=1)
    Xte, yte = _planted(3000, seed=2)
    rho = stats.spearman(models.RidgeReturn().fit(Xtr, ytr).predict(Xte), yte)
    assert rho > 0.2
    rho_cb = stats.spearman(models.CatBoostReturn().fit(Xtr, ytr).predict(Xte), yte)
    assert rho_cb > 0.2
    p = models.LogisticSign().fit(Xtr, (ytr > 0).astype(float)).predict(Xte)
    assert stats.auc(p, (yte > 0).astype(float)) > 0.6


def test_pure_noise_no_signal():
    Xtr, ytr = _planted(2000, seed=3, k=20, beta=0.0)
    Xte, yte = _planted(3000, seed=4, k=20, beta=0.0)
    assert abs(stats.spearman(models.RidgeReturn().fit(Xtr, ytr).predict(Xte), yte)) < 0.08
    assert abs(stats.spearman(models.CatBoostReturn().fit(Xtr, ytr).predict(Xte), yte)) < 0.08


def test_scaler_and_medians_from_train_only():
    rng = np.random.default_rng(5)
    Xtr = pd.DataFrame({"a": rng.standard_normal(500), "b": rng.standard_normal(500) * 3 + 2, "c": np.nan})
    Xtr.loc[::7, "a"] = np.nan
    ytr = rng.standard_normal(500)
    m = models.RidgeReturn().fit(Xtr, ytr)
    filled = Xtr.copy()
    filled["a"] = filled["a"].fillna(Xtr["a"].median())
    np.testing.assert_allclose(m.prep_.med_, [Xtr["a"].median(), Xtr["b"].median(), 0.0])
    np.testing.assert_allclose(m.prep_.scaler_.mean_, filled[["a", "b"]].assign(c=0.0).mean().to_numpy())
    coef_before = m.model_.coef_.copy()
    mean_before = m.prep_.scaler_.mean_.copy()
    med_before = m.prep_.med_.copy()
    Xte = pd.DataFrame({"a": [1e6, np.nan], "b": [-1e6, 1e6], "c": [5.0, np.nan]})
    m.predict(Xte)
    np.testing.assert_array_equal(coef_before, m.model_.coef_)
    np.testing.assert_array_equal(mean_before, m.prep_.scaler_.mean_)
    np.testing.assert_array_equal(med_before, m.prep_.med_)


def test_zero_and_expanding_freq():
    X = pd.DataFrame({"x": np.arange(10.0)})
    y = np.array([1, 0, 1, 1, np.nan, 0, 1, 0, 1, 1.0])
    assert (models.ZeroReturn().fit(X, y).predict(X) == 0).all()
    p = models.ExpandingFreq().fit(X, y).predict(X)
    np.testing.assert_allclose(p, np.full(10, np.nanmean(y)))


def test_ewma_logvar_truncation(daily):
    full = models.ewma_logvar(daily, lam=0.94).to_numpy()
    assert np.isfinite(full).all()
    rng = np.random.default_rng(6)
    for t in rng.integers(0, len(daily), 20):
        part = models.ewma_logvar(daily.iloc[: t + 1], lam=0.94).iloc[-1]
        assert np.isclose(part, full[t])


def _regime_logrets(n, seed):
    rng = np.random.default_rng(seed)
    s = np.zeros(n, int)
    for t in range(1, n):
        s[t] = s[t - 1] if rng.random() < 0.98 else 1 - s[t - 1]
    mu = np.array([0.0005, -0.0005])
    sd = np.array([0.005, 0.02])
    return mu[s] + sd[s] * rng.standard_normal(n)


def test_hmm_forecast_truncation():
    x = _regime_logrets(1500, seed=7)
    hmm = models.HMM2().fit(x[:1000])
    full = hmm.forecast(x, h=5)
    rng = np.random.default_rng(8)
    for t in rng.integers(0, len(x), 20):
        part = hmm.forecast(x[: t + 1], h=5)[-1]
        assert np.isclose(part, full[t], rtol=1e-10, atol=1e-14)


def test_hmm_filter_probs_sum_to_one():
    x = _regime_logrets(1500, seed=9)
    hmm = models.HMM2().fit(x[:1000])
    P = hmm.filter_probs(x)
    assert P.shape == (len(x), 2)
    np.testing.assert_allclose(P.sum(axis=1), 1.0, atol=1e-12)
    assert (P >= 0).all() and (P <= 1).all()


def test_har_fits_planted_vol_relation():
    rng = np.random.default_rng(10)
    n = 2000
    X = pd.DataFrame({"har1": rng.standard_normal(n), "har5": rng.standard_normal(n), "har22": rng.standard_normal(n)})
    y = 0.5 * X["har1"] + 0.3 * X["har22"] + 0.1 * rng.standard_normal(n)
    m = models.HAR().fit(X, y)
    np.testing.assert_allclose(m.coef_, [0.0, 0.5, 0.0, 0.3], atol=0.05)


def test_sign_models_reject_raw_returns():
    rng = np.random.default_rng(11)
    X = pd.DataFrame(rng.standard_normal((300, 3)), columns=["a", "b", "c"])
    r = 0.01 * rng.standard_normal(300)
    for model in (models.LogisticSign(), models.CatBoostSign(), models.ExpandingFreq()):
        with pytest.raises(ValueError, match="0/1"):
            model.fit(X, r)


def test_sign_models_binary_labels_not_constant():
    rng = np.random.default_rng(12)
    X = pd.DataFrame(rng.standard_normal((300, 3)), columns=["a", "b", "c"])
    r = 0.01 * rng.standard_normal(300)
    yb = (r > 0).astype(float)
    assert 0.0 < models.ExpandingFreq().fit(X, yb).p_ < 1.0
    assert models.LogisticSign().fit(X, yb).model_ is not None


def test_har_nan_features_give_nan_predictions():
    rng = np.random.default_rng(13)
    n = 100
    X = pd.DataFrame({c: rng.standard_normal(n) for c in ["har1", "har5", "har22"]})
    X.loc[:49, "har1"] = np.nan
    y = rng.standard_normal(n)
    p = models.HAR().fit(X, y).predict(X)
    assert np.isnan(p[:50]).all() and np.isfinite(p[50:]).all()


def test_ewma_logvar_missing_bar_is_nan(daily):
    d = daily.iloc[:60].copy()
    d.loc[d.index[20], ["high", "low"]] = np.nan
    e = models.ewma_logvar(d).to_numpy()
    assert np.isnan(e[20])
    assert np.isfinite(np.delete(e, 20)).all()
    assert e[21] != e[19]
