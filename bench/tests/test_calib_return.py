"""Checks for bench/post/calib_return_control.py (P8 positive control). Synthetic frames only, never bench/data/. < 60 s."""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bench import run_common as rc  # noqa: E402
from bench import run_feature_lab as rfl  # noqa: E402
from bench.lib import data, stats  # noqa: E402
from bench.post import calib_return_control as cr  # noqa: E402
from bench.tests.conftest import synthetic_daily  # noqa: E402
from feature_lab.contract import load_feature  # noqa: E402
from feature_lab.stats import block_permutation_pvalue  # noqa: E402


def _no_nonstandard_json(text: str):
    def _raise(token):
        raise ValueError(f"nonstandard JSON constant {token}")
    return json.loads(text, parse_constant=_raise)


def test_planted_control_has_expected_rank_correlation():
    rng = np.random.default_rng(1)
    n = 200_000
    y = rng.standard_normal(n)
    g = cr.normal_scores(y)
    eps = rng.standard_normal(n)
    ctrl = cr.plant(g, eps, 0.3)
    got = stats.spearman(ctrl, y)
    assert abs(got - cr.ic_theory(0.3)) < 0.01
    assert abs(cr.ic_theory(0.3) - 6 / math.pi * math.asin(0.15)) < 1e-12


def test_normal_scores_nan_where_target_nan():
    y = np.array([3.0, np.nan, 1.0, 2.0])
    g = cr.normal_scores(y)
    assert np.isnan(g[1]) and np.isfinite(g[[0, 2, 3]]).all()
    assert g[2] < g[3] < g[0]


def test_power_at_rho_zero_is_about_alpha_ic_summary():
    rng = np.random.default_rng(2)
    n = 3000                                       # about 12 calendar years of business days
    dates = pd.Series(pd.bdate_range("2000-01-03", periods=n))
    reps = 600
    hits = 0
    for rep in range(reps):
        y = rng.standard_normal(n)
        pred = cr.plant(cr.normal_scores(y), rng.standard_normal(n), 0.0)
        s = stats.ic_summary(dates, pred, y)
        hits += s["p_one_sided"] < cr.ALPHA
    assert 0.02 <= hits / reps <= 0.10


def test_power_at_rho_zero_is_about_alpha_block_permutation():
    rng = np.random.default_rng(3)
    n = 600
    reps = 200
    hits = 0
    for rep in range(reps):
        y = pd.Series(rng.standard_normal(n))
        pred = pd.Series(rng.standard_normal(n))
        p = block_permutation_pvalue(pred, y, "continuous", cr.BLOCK, 50, rep)
        hits += p < cr.ALPHA
    assert 0.01 <= hits / reps <= 0.12             # a test stuck at p = 1 (never rejects) fails the lower bound


def test_block_permutation_has_power_for_a_strong_pair():
    rng = np.random.default_rng(4)
    n = 600
    reps = 20
    hits = 0
    for rep in range(reps):
        y = rng.standard_normal(n)
        pred = cr.plant(cr.normal_scores(y), rng.standard_normal(n), 0.5)
        p = block_permutation_pvalue(pd.Series(pred), pd.Series(y), "continuous", cr.BLOCK, 50, rep)
        hits += p < cr.ALPHA
    assert hits / reps >= 0.9


def test_mde_interpolation_on_hand_curve():
    ic = [0.01, 0.02, 0.03, 0.04]
    power = [0.1, 0.5, 0.7, 0.9]
    assert cr.mde_interp(ic, power) == pytest.approx(0.035)
    assert math.isnan(cr.mde_interp(ic, [0.1, 0.2, 0.3, 0.7]))
    assert cr.mde_interp(ic, [0.9, 0.9, 0.9, 0.9]) == pytest.approx(0.01)


def test_finite_or_none_replaces_nonfinite_recursively():
    obj = {"a": float("nan"), "b": [1.0, float("inf"), {"c": np.float64("nan")}], "d": 2.5, "e": "x"}
    assert cr.finite_or_none(obj) == {"a": None, "b": [1.0, None, {"c": None}], "d": 2.5, "e": "x"}


def test_level_a_small_synthetic_asset_power_and_target():
    asset = next(a for a in rc.assets("dev") if a.name == "DEVSYN")     # 6000-row synthetic frame, loader is real
    power, mde = cr.level_a([asset], (1,), reps=20, n_perm=20)
    assert list(power["rho"]) == list(cr.RHOS)
    assert len(power) == len(cr.RHOS) and set(power["horizon"]) == {1}
    assert {"power_ic_summary", "power_block_perm", "ic_theory", "ic_pooled_mean"} <= set(power.columns)
    top = power[power["rho"] == max(cr.RHOS)].iloc[0]
    zero = power[power["rho"] == 0.0].iloc[0]
    assert top["power_ic_summary"] >= zero["power_ic_summary"] + 0.5
    assert top["power_block_perm"] >= zero["power_block_perm"] + 0.5
    assert zero["power_ic_summary"] <= 0.3                                # about alpha with 20 reps
    # target check: a misaligned target would give an IC near 0 instead of the theory value
    assert abs(top["ic_pooled_mean"] - top["ic_theory"]) < 0.02
    assert set(mde["test"]) == {"ic_summary", "block_perm"}
    assert set(mde["p_sidedness"]) == {"one-sided (IC>0)", "two-sided (|IC|)"}
    ic_row = mde[mde["test"] == "ic_summary"].iloc[0]
    assert math.isfinite(ic_row["mde_pooled_ic"])


def test_main_merges_summary_across_levels(tmp_path, monkeypatch):
    monkeypatch.setattr(cr, "ROOT", tmp_path)                             # write under tmp, never bench/results
    out = tmp_path / "bench" / "results" / "dev" / "post" / "calib_return"
    out.mkdir(parents=True)
    (out / "summary.json").write_text(json.dumps({"sentinel": {"keep": True}}))

    cr.main(["--run", "dev", "--level", "a", "--assets", "DEVSYN", "--reps", "2"])
    s1 = _no_nonstandard_json((out / "summary.json").read_text())
    assert s1["sentinel"] == {"keep": True}
    assert s1["mde"] and s1["assets_a"] == ["DEVSYN"] and "level_a" in s1["runtime_s"]
    assert (out / "mde.csv").exists() and (out / "power_scoring.csv").exists()

    def fake_level_b(assets, seeds, run, out_, s):                        # level b is heavy; only the merge is tested
        P = pd.DataFrame({"asset": ["DEVSYN"], "horizon": [1], "verdict": ["FAIL"], "label": ["FAIL"], "ic": [0.0]})
        checks = {"pvalue_recompute_mismatches": 0, "fdr_reason_mismatches": 0, "fdr_reason_checked": 0}
        return P, [{"asset": "DEVSYN", "pass_rate": 0.0}], checks

    monkeypatch.setattr(cr, "level_b", fake_level_b)
    cr.main(["--run", "dev", "--level", "b", "--assets", "DEVSYN"])
    s2 = _no_nonstandard_json((out / "summary.json").read_text())
    assert s2["mde"] == s1["mde"]                                          # level a result survives level b
    assert s2["sentinel"] == {"keep": True}
    assert s2["pass_rate_by_beta"] == [{"asset": "DEVSYN", "pass_rate": 0.0}]
    assert {"level_a", "level_b"} <= set(s2["runtime_s"])
    assert (out / "pipeline.csv").exists()


def test_level_a_merges_csvs_by_asset(tmp_path, monkeypatch):
    monkeypatch.setattr(cr, "ROOT", tmp_path)
    out = tmp_path / "bench" / "results" / "dev" / "post" / "calib_return"
    out.mkdir(parents=True)
    pd.DataFrame({"asset": ["OTHER"], "horizon": [1], "test": ["ic_summary"], "mde_pooled_ic": [0.5]}).to_csv(
        out / "mde.csv", index=False)
    pd.DataFrame({"asset": ["OTHER"], "horizon": [1], "rho": [0.0]}).to_csv(out / "power_scoring.csv", index=False)

    cr.main(["--run", "dev", "--level", "a", "--assets", "DEVSYN", "--reps", "2"])
    cr.main(["--run", "dev", "--level", "a", "--assets", "DEVSYN", "--reps", "2"])     # rerun replaces, never appends
    mde = pd.read_csv(out / "mde.csv")
    power = pd.read_csv(out / "power_scoring.csv")
    assert (mde["asset"] == "OTHER").sum() == 1 and (power["asset"] == "OTHER").sum() == 1
    assert (mde["asset"] == "DEVSYN").sum() == 2 * len(cr.HORIZONS)                  # 2 tests per horizon, once
    assert (power["asset"] == "DEVSYN").sum() == len(cr.HORIZONS) * len(cr.RHOS)
    s = _no_nonstandard_json((out / "summary.json").read_text())
    assert s["assets_a"] == ["OTHER", "DEVSYN"] and s["reps_by_asset"] == {"DEVSYN": 2}
    assert {r["asset"] for r in s["mde"]} == {"OTHER", "DEVSYN"}


def test_inject_beta_zero_returns_original_frame_exactly():
    d = synthetic_daily(n=400, seed=5)
    s = np.random.default_rng(0).standard_normal(len(d))
    pd.testing.assert_frame_equal(cr.inject(d, s, 0.0), d)


def test_inject_keeps_ohlc_consistent_and_plants_the_correlation():
    d = synthetic_daily(n=20_000, seed=6)
    rng = np.random.default_rng(7)
    s = rng.standard_normal(len(d))
    beta = 0.5
    m = cr.inject(d, s, beta)
    assert (m["high"] >= np.maximum(m["open"], m["close"]) - 1e-12).all()
    assert (m["low"] <= np.minimum(m["open"], m["close"]) + 1e-12).all()
    assert (m["volume"] == d["volume"]).all()
    r_new = np.diff(np.log(m["close"].to_numpy(float)))
    r_old = np.diff(np.log(d["close"].to_numpy(float)))
    sd = r_old.std(ddof=1)
    assert np.allclose(r_new - r_old, beta * sd * s[:-1], atol=1e-9)
    corr = np.corrcoef(s[:-1], r_new)[0, 1]
    assert abs(corr - beta / math.sqrt(1 + beta ** 2)) < 0.02


def test_planted_series_unit_variance_and_ar1_persistence():
    iid = cr.planted_series("iid", 0)
    ar = cr.planted_series("ar1", 0)
    assert abs(iid.std(ddof=1) - 1) < 1e-9 and abs(iid.mean()) < 1e-9
    assert abs(ar.std(ddof=1) - 1) < 1e-9
    x = ar.to_numpy()
    assert np.corrcoef(x[:-1], x[1:])[0, 1] > 0.8


def test_planted_series_covers_a_1962_start_calendar():
    s_cal = cr.planted_series("iid", 0)
    rows = pd.DatetimeIndex(pd.bdate_range("1962-01-02", periods=500))
    assert np.isfinite(s_cal.reindex(rows).to_numpy(float)).all()


def test_feature_module_is_causal_and_reads_planted_series(tmp_path):
    cal_s = cr.planted_series("iid", 3)
    series = cr.write_series(tmp_path / "s.parquet", cal_s)
    mod = cr.write_module(tmp_path / "ctrl_test.py", "ctrl_test", series)
    feat = load_feature(str(mod))
    assert feat.name == "ctrl_test" and feat.kind == "continuous"
    fl = data.to_feature_lab_frame(synthetic_daily(n=300, seed=8), "TST")
    full = feat.compute(fl).to_numpy(float)
    day = pd.to_datetime(fl["ts"], utc=True).dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
    assert np.allclose(full, cal_s.reindex(pd.DatetimeIndex(day)).to_numpy(float))
    for t in (0, 1, 57, 150, 299):
        online = feat.compute(fl.iloc[: t + 1]).iloc[-1]
        assert online == pytest.approx(full[t])


def test_feature_module_dates_match_inject_date_mapping(tmp_path):
    d = synthetic_daily(n=400, seed=12)
    s_cal = cr.planted_series("iid", 4)
    s_rows = s_cal.reindex(pd.DatetimeIndex(d["date"])).to_numpy(float)
    fl = data.to_feature_lab_frame(cr.inject(d, s_rows, 0.5), "TST")
    # the New York session date that the module keys on must be the daily date that inject() used
    day = pd.to_datetime(fl["ts"], utc=True).dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
    assert (pd.DatetimeIndex(day).to_numpy() == pd.DatetimeIndex(d["date"]).to_numpy()).all()
    series = cr.write_series(tmp_path / "s.parquet", s_cal)
    mod = cr.write_module(tmp_path / "ctrl_align.py", "ctrl_align", series)
    assert np.allclose(load_feature(str(mod)).compute(fl).to_numpy(float), s_rows)


def test_pipeline_run_rejects_dates_outside_planted_calendar():
    s_cal = cr.planted_series("iid", 0)
    pre_1960 = synthetic_daily(n=60, seed=10)
    pre_1960["date"] = pd.bdate_range("1959-12-01", periods=60)
    weekend = synthetic_daily(n=60, seed=10)
    weekend.loc[5, "date"] = pd.Timestamp("2000-01-08")                  # a Saturday
    for bad in (pre_1960, weekend):
        with pytest.raises(ValueError, match="does not cover"):
            cr.pipeline_run("TST", bad, "iid", 0.1, 0, s_cal, Path("unused.parquet"), None, None, {})


def test_pipeline_run_small_dev_frame(tmp_path):
    daily = synthetic_daily(n=1500, seed=9)
    s = dict(rc.settings("dev"))
    cfg_path = tmp_path / "config_dev.yaml"
    rfl.write_config(cfg_path, s)
    from feature_lab.config import load_config
    cfg = load_config("full", str(cfg_path))
    dirs = {k: tmp_path / k for k in ("series", "modules", "fl_data", "fl_runs")}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    s_cal = cr.planted_series("iid", 0)
    series = cr.write_series(dirs["series"] / "iid_s0.parquet", s_cal)
    recs, checks = cr.pipeline_run("TST", daily, "iid", 0.1, 0, s_cal, series, cfg_path, cfg, dirs)
    assert [r["horizon"] for r in recs] == list(cr.HORIZONS)
    assert checks["pvalue_recompute_mismatches"] == 0
    assert checks["fdr_reason_mismatches"] == 0
    assert all(r["label"] in ("PASS", "PASS(weak)", "WARN", "FAIL") for r in recs)
    assert (dirs["fl_runs"] / recs[0]["run_dir"] / "results.json").exists()
    # substantive: the planted beta = 0.1 must reach feature_lab's h=1 IC (measured 0.059 here; the unmodified
    # frame gives -0.040 at the same seed, so a mutant that ignores beta fails this)
    ic_h1 = next(r["ic"] for r in recs if r["horizon"] == 1)
    assert ic_h1 >= 0.03
    pr = cr.pass_by_beta(pd.DataFrame(recs).assign(beta=0.1, variant="iid"))
    assert {"pass_rate", "wilson_lo", "wilson_hi", "ic_mean"} <= set(pr[0])
