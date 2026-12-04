"""Tests for adapter.py on synthetic, non-financial series. Run: pytest generalize -q"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import adapter as A
import feature_lab.check as flc


def _demand(n=900, seed=0):
    rng = np.random.default_rng(seed)
    weekly = 1 + 0.3 * np.sin(2 * np.pi * np.arange(n) / 7)
    y = 200 * weekly * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    t = pd.date_range("2020-01-01", periods=n, freq="D")
    return pd.DataFrame({"day": t, "covers": y, "temp": rng.normal(15, 5, n)})


def _cfg(**kw):
    base = dict(horizons=(1,), permutation_n=49, leak_samples=50, block=7, embargo=7)
    base.update(kw)
    return A.general_config(**base)


def test_target_swap_is_restored():
    df = A.series_frame(_demand(), "day", "covers")
    orig = flc.forward_return
    A.check_series([A.column_feature("temp")], df, _cfg(), outcome="change")
    assert flc.forward_return is orig


def test_log_growth_equals_shipped_target():
    df = A.series_frame(_demand(), "day", "covers")
    a = A.OUTCOMES["log_growth"](df, 3)
    b = flc.forward_return(df, 3)
    pd.testing.assert_series_equal(a, b)


def test_planted_effect_found_and_noise_not():
    df = A.series_frame(_demand(), "day", "covers")
    drv = pd.Series(np.random.default_rng(1).standard_normal(len(df)), index=df.index)
    d2 = A.plant_effect(df, drv, 0.5, h=1)
    d2["drv"] = drv.to_numpy()
    rep = A.check_series([A.column_feature("drv"), A.column_feature("temp")], d2, _cfg())
    v = {r.name: r.per_horizon[1]["verdict"] for r in rep}
    assert v["drv"] in ("PASS", "WARN")
    assert v["temp"] == "FAIL"


def test_future_peeking_feature_is_caught():
    df = A.series_frame(_demand(), "day", "covers")
    peek = A.make_feature("peek", lambda d: d["close"].shift(-1), warmup=0)
    rep = A.check_series([peek], df, _cfg())[0]
    assert not rep.leakage.passed and rep.verdict.level == "FAIL"


def test_fold_capacity_flags_short_history():
    cap = A.fold_capacity(731, A.general_config(horizons=(1, 7)))
    assert cap[1]["assessable"] and not cap[7]["assessable"]
    assert cap[7]["min_rows_needed"] == 8 * (30 * 7 + 2 * 28)


def test_decision_audit_says_insufficient_on_few_decisions():
    df = A.series_frame(_demand(60), "day", "covers")
    act = pd.Series(False, index=df.index)
    act.iloc[::5] = True                                   # 12 decisions
    rec = A.decision_record(df, act, horizon=1, cost=1.0)
    assert len(rec) < 30
    assert A.audit_decisions(rec)["verdict"].startswith("INSUFFICIENT")


def test_series_dataset_rejects_nonpositive():
    t = pd.date_range("2020-01-01", periods=200, freq="h")
    f = pd.DataFrame({"t": t, "v": np.r_[0.0, np.ones(199)]})
    with pytest.raises(ValueError):
        A.series_dataset(f, "t", "v", "1D", "X")


# ---- helpers added for PREREG_2026-11-30 ----------------------------------

def test_trailing_outcomes_use_only_past_window_and_future_value():
    df = A.series_frame(_demand(100), "day", "covers")
    c = df["close"].to_numpy()
    v = A.OUTCOMES["vs_trailing"](df, 2).to_numpy()
    e = A.trailing("excess", 5)(df, 1).to_numpy()
    assert np.isclose(v[40], np.log(c[42]) - np.log(c[13:41].mean()))
    assert np.isclose(e[40], c[41] - c[36:41].mean())
    assert np.isnan(v[26]) and np.isnan(v[-1])


def test_noise_features_are_deterministic_and_leak_free():
    df = A.series_frame(_demand(300), "day", "covers")
    nf = A.noise_features(2, 2)
    a, b = nf[3].compute(df), A.noise_features(2, 2)[3].compute(df)
    pd.testing.assert_series_equal(a, b)
    assert a.autocorr(1) > 0.7 and abs(nf[0].compute(df).autocorr(1)) < 0.2
    rep = A.check_series(nf + [A.anomaly_feature("temp", 28)], df, _cfg())
    assert all(r.leakage.passed for r in rep)


def test_both_leak_controls_are_caught_and_column_leak_is_not():
    df = A.series_frame(_demand(), "day", "covers")
    reps = A.check_series(A.leak_controls("temp"), df, _cfg())
    assert all((not r.leakage.passed) and r.verdict.level == "FAIL" for r in reps)
    d3, f3 = A.column_leak(df, A.OUTCOMES["log_growth"], 1)
    r3 = A.check_series([f3], d3, _cfg())[0]
    assert r3.leakage.passed and abs(r3.per_horizon[1]["ic_mean"]) > 0.9


def test_effective_directions_matches_study(tmp_path):
    from deal_lab import Study
    rng = np.random.default_rng(3)
    t = pd.date_range("2020-01-01", periods=24 * 400, freq="h")
    common = np.cumsum(rng.normal(0, 0.01, len(t)))
    dss, rets = [], {}
    for i in range(4):
        y = 100 * np.exp(common * (i % 2 + 0.5) + np.cumsum(rng.normal(0, 0.01, len(t))))
        ds = A.series_dataset(pd.DataFrame({"t": t, "v": y}), "t", "v", "1D", f"S{i}")
        dss.append(ds)
    st = Study(dss, workdir=tmp_path)
    st.carve_holdout(months=2)
    ref = st.correlation_structure()
    for d in dss:
        r = st.holdout.research(d).entry
        rets[d.symbol] = pd.Series(np.log(r["close"]).diff().to_numpy(), index=r["ts"])
    mine = A.effective_directions(pd.DataFrame(rets))
    assert np.isclose(mine["effective_directions"], ref["effective_directions"])
    assert 1.0 < mine["effective_directions"] < 4.0


def test_effective_directions_controls():
    rng = np.random.default_rng(4000)
    ind = pd.DataFrame(rng.standard_normal((100, 10)))
    base = rng.standard_normal(100)
    cop = pd.DataFrame({i: base + 0.05 * rng.standard_normal(100) for i in range(10)})
    assert A.effective_directions(ind)["effective_directions"] > 5
    assert A.effective_directions(cop)["effective_directions"] < 1.5


def test_placebos_sign_flip_rarely_called():
    rng = np.random.default_rng(5)
    rec = pd.DataFrame({"payoff": rng.normal(0, 1, 200)})
    p = A.placebos(rec, eligible_payoffs=rng.normal(0, 1, 600), n=40)
    assert p["sign_flip_called_frac"] <= 0.15
    assert 0 <= p["rule_percentile"] <= 100


def _raw_retail():
    rows = [
        # Invoice, StockCode, Quantity, InvoiceDate, Price, Customer ID, Country
        ("1", "85123A", 2, "2010-11-30 10:00", 2.5, 1.0, "United Kingdom"),
        ("2", "85123a", 1, "2010-12-01 09:00", 2.5, 2.0, "France"),      # overlap: dropped from sheet 1
        ("C3", "22000", -1, "2010-11-30 11:00", 1.0, 1.0, "United Kingdom"),
        ("4", "POST", 1, "2010-11-30 12:00", 18.0, 1.0, "France"),
        ("5", "22000", 0, "2010-11-30 12:00", 1.0, 1.0, "United Kingdom"),
    ]
    s2 = [("2", "85123A", 1, "2010-12-01 09:00", 2.5, 2.0, "France"),
          ("6", "22001", 4, "2010-12-02 09:00", 1.0, 1.0, "United Kingdom")]
    cols = ["Invoice", "StockCode", "Quantity", "InvoiceDate", "Price", "Customer ID", "Country"]
    return [pd.DataFrame(rows, columns=cols), pd.DataFrame(s2, columns=cols)]


def test_clean_retail_rules():
    d, log = A.clean_retail(_raw_retail())
    assert log["overlap_rows_dropped"] == 1 and log["cancellation_rows"] == 1
    assert log["nonpositive_rows"] == 1 and log["nonproduct_rows"] == 1
    assert sorted(d["Invoice"]) == ["1", "2", "6"]
    assert set(d["StockCode"]) == {"85123A", "22001"}
    day = A.retail_daily(d)
    assert len(day) == 3 and day["close"].iloc[0] == 5.0
    assert day["new_customer_share"].tolist() == [1.0, 1.0, 0.0]
    assert day["days_to_xmas"].iloc[0] == 25.0


def test_launch_record_window_and_payoff():
    d, _ = A.clean_retail(_raw_retail())
    rec = A.launch_record(d, start="2010-12-01", end="2010-12-31", margin=0.3, cost=1.0)
    assert rec["StockCode"].tolist() == ["22001"]
    assert np.isclose(rec["payoff"].iloc[0], 0.3 * 4.0 - 1.0)


def test_small_sample_power_is_not_assessable():
    df = A.head_frame(A.series_frame(_demand(), "day", "covers"), 60)
    cap = A.fold_capacity(len(df), A.general_config(horizons=(1,), embargo=7))
    assert not cap[1]["assessable"]
