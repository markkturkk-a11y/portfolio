"""Tests for bench/post/calib_null_feature_lab.py (P7). Synthetic data only (conftest.synthetic_daily); never bench/data.

The dev smoke run writes into pytest's tmp_path, not into bench/results. Runtime well under 60 s.
"""
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench import run_feature_lab as rfl  # noqa: E402
from bench.lib import data  # noqa: E402
from bench.tests.conftest import synthetic_daily  # noqa: E402
from feature_lab.contract import load_feature  # noqa: E402

_spec = importlib.util.spec_from_file_location("calib_null_feature_lab", ROOT / "bench" / "post" / "calib_null_feature_lab.py")
cal = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cal)


def _fl_frame(n=400, seed=3):
    return data.to_feature_lab_frame(synthetic_daily(n=n, seed=seed), "TESTSYM")


def test_generated_module_is_deterministic_and_causal(tmp_path):
    fl = _fl_frame()
    for kind in ("ar099", "rw"):
        path = cal.write_noise_module(tmp_path, kind, 4)
        feat = load_feature(str(path))
        assert feat.name == f"noise_{kind}_4" and feat.kind == "continuous" and feat.warmup == 0 and feat.seed == 4
        full = feat.compute(fl)
        again = load_feature(str(path)).compute(fl)
        assert np.array_equal(full.to_numpy(), again.to_numpy())          # deterministic
        for t in (1, 2, 50, 199, len(fl) - 2):                            # causal: prefix values equal full values
            online = feat.compute(fl.iloc[: t + 1]).iloc[-1]
            assert online == full.iloc[t] or (np.isnan(online) and np.isnan(full.iloc[t]))
        # the value is the series at the New York session date of ts
        dates = pd.to_datetime(fl["ts"], utc=True).dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
        expected = cal.noise_series(kind, 4).reindex(pd.DatetimeIndex(dates)).to_numpy(float)
        assert np.array_equal(full.to_numpy(), expected)


@pytest.mark.parametrize("when, finite", [
    ("1949-01-03 16:00", False),   # before the calendar (a Monday)
    ("2010-01-02 16:00", False),   # Saturday inside the calendar range
    ("2010-01-03 16:00", False),   # Sunday inside the calendar range
    ("2031-01-02 16:00", False),   # after the calendar (a Friday)
    ("2010-01-04 16:00", True),    # Monday inside the calendar range
])
def test_dates_off_calendar_are_nan(when, finite):
    ts = pd.Timestamp(when, tz="America/New_York").tz_convert("UTC")
    out = cal.noise_feature(pd.DataFrame({"ts": [ts]}), "iid", 0)
    assert np.isfinite(out.iloc[0]) == finite


def test_ar_lag1_autocorrelation_and_unit_variance():
    seeds = range(10)
    for kind, phi in (("ar09", 0.9), ("ar099", 0.99)):
        r1, var = [], []
        for s in seeds:
            x = cal.noise_series(kind, s).to_numpy()
            r1.append(np.corrcoef(x[:-1], x[1:])[0, 1])
            var.append(x.var())
        assert abs(np.mean(r1) - phi) < 0.02, (kind, np.mean(r1))
        assert abs(np.mean(var) - 1.0) < 0.15, (kind, np.mean(var))
    # iid: no lag-1 autocorrelation, unit variance
    x = cal.noise_series("iid", 0).to_numpy()
    assert abs(np.corrcoef(x[:-1], x[1:])[0, 1]) < 0.03 and abs(x.var() - 1) < 0.05
    # rw: increments are standard normal
    d = np.diff(cal.noise_series("rw", 0).to_numpy())
    assert abs(d.std() - 1) < 0.05


def test_kind_offsets_do_not_collide():
    # every (kind, seed) pair within the allowed range must map to its own rng stream id
    ids = [s + off for off in cal.KIND_OFFSET.values() for s in range(cal.MAX_PER_KIND)]
    assert len(set(ids)) == len(ids)
    # the bound is what keeps this true: iid seed 1000 and ar09 seed 0 would share stream 1000 (see MAX_PER_KIND)
    assert cal.MAX_PER_KIND <= min(off for k, off in cal.KIND_OFFSET.items() if k != "iid")


def test_run_analysis_rejects_bad_inputs(tmp_path):
    with pytest.raises(ValueError, match="unknown asset"):
        cal.run_analysis("dev", ["DEVSYN", "NOPE"], 1, ["iid"], tmp_path)
    with pytest.raises(ValueError, match="no assets"):
        cal.run_analysis("dev", [], 1, ["iid"], tmp_path)
    with pytest.raises(ValueError, match="per_kind"):
        cal.run_analysis("dev", ["DEVSYN"], 0, ["iid"], tmp_path)
    with pytest.raises(ValueError, match="per_kind"):
        cal.run_analysis("dev", ["DEVSYN"], cal.MAX_PER_KIND + 1, ["iid"], tmp_path)


def test_min_detectable_rate_hand_values():
    # n = 25: the smallest flagged count is 4 (Wilson lower bound 0.064 > 0.05), 3 is not flagged
    assert cal.flag_min_count(25) == 4
    assert cal.flag_min_count(100) == 10
    # P(flag | p) = P(X >= 4 | n = 25, p) reaches 0.8 at the rate returned here, and not below it
    p_min = cal.min_detectable_rate(25)
    assert abs(cal.st.binom.sf(3, 25, p_min) - 0.8) < 1e-6
    assert p_min > 0.10                                    # the power at 0.10 is far below 0.8 (about 0.24)
    assert cal.min_detectable_rate(0) is None


def test_wilson_hand_value():
    # hand: p = 0.25, z^2 = 3.8415, n = 20: centre = (0.25 + z^2/40) / (1 + z^2/20) = 0.29030;
    # half = z * sqrt(0.25*0.75/20 + z^2/1600) / (1 + z^2/20) = 0.17843  ->  (0.11187, 0.46873)
    lo, hi = cal.wilson(5, 20)
    assert abs(lo - 0.11187) < 1e-4 and abs(hi - 0.46873) < 1e-4
    lo0, hi0 = cal.wilson(0, 100)
    assert abs(lo0) < 1e-12 and abs(hi0 - 0.0370) < 1e-3    # k = 0: lower bound 0, upper about 3.84 / (n + 3.84)
    lo1, hi1 = cal.wilson(100, 100)
    assert abs(hi1 - 1.0) < 1e-12 and abs(lo1 - 0.9630) < 1e-3


def _row(feature, verdict, p, kind="continuous", reasons=(), noise_kind="iid"):
    return {"asset": "A1", "batch": "N", "feature": feature, "kind": kind, "seed": 0, "noise_kind": noise_kind,
            "horizon": 1, "verdict": verdict, "ic": 0.0, "p-value": round(p, 4), "p_exact": p,
            "reasons": " | ".join(reasons), "_fdr_fail_reason": any("IC not significant after FDR" in r
                                                                  for r in reasons)}


def test_labels_fdr_and_cell_on_synthetic_rows():
    # BH at alpha 0.05 over 5 p-values (thresholds 0.01, 0.02, 0.03, 0.04, 0.05): ranks 1 and 2 are rejected
    rows = [
        _row("f1", "PASS", 0.0005),                                 # PASS, fdr True
        _row("f2", "WARN", 0.004),                                  # WARN, fdr True
        _row("f3", "PASS", 0.0001, kind="categorical"),             # categorical PASS -> PASS(weak)
        _row("f4", "FAIL", 0.5, reasons=["IC not significant after FDR"]),
        _row("f5", "FAIL", 0.9, reasons=["IC below ic_min"]),
    ]
    V, mismatch, checked = rfl.finalize_verdicts(rows, 0.05)
    lab = dict(zip(V.feature, V.label))
    assert lab == {"f1": "PASS", "f2": "WARN", "f3": "PASS(weak)", "f4": "FAIL", "f5": "FAIL"}
    fdr = dict(zip(V.feature, V.fdr_passed))
    assert fdr["f1"] and fdr["f2"] and fdr["f3"] and not fdr["f4"]
    assert mismatch == 0 and checked == 4                       # f5 has no determinable FDR outcome
    # cell on the verdict rows: false PASS = PASS + PASS(weak) = 2 of 5. Wilson(2, 5) from the closed form
    # centre = (p + z^2/2n) / (1 + z^2/n), half = z sqrt(p(1-p)/n + z^2/4n^2) / (1 + z^2/n), p = 0.4:
    # (0.117621, 0.769276), computed independently with plain floats
    c = cal.cell(V)
    assert c["n"] == 5 and c["counts"] == {"PASS": 1, "PASS(weak)": 1, "WARN": 1, "FAIL": 2}
    assert abs(c["false_pass_rate"] - 0.4) < 1e-12
    lo, hi = c["false_pass_ci95"]
    assert abs(lo - 0.117621) < 1e-5 and abs(hi - 0.769276) < 1e-5
    assert c["anti_conservative"] is True                       # lower bound 0.118 > 0.05 (k = 2 is the flag count)
    assert cal.flag_min_count(5) == 2
    assert c["min_detectable_false_pass_rate"] == cal.min_detectable_rate(5)


def test_dev_smoke_summary_keys_and_counts(tmp_path):
    summary = cal.main(["--run", "dev", "--per-kind", "2", "--kinds", "iid", "--assets", "DEVSYN"], out_root=tmp_path)
    for key in ("results", "reading", "settings", "runtime_s", "pvalue_recompute_mismatches",
                "fdr_reason_mismatches", "n_features", "kinds", "assets"):
        assert key in summary
    assert summary["pvalue_recompute_mismatches"] == 0
    assert summary["fdr_reason_mismatches"] == 0
    v = pd.read_csv(tmp_path / "verdicts.csv")
    assert len(v) == 2 * 3                                    # 2 features x 3 horizons
    assert set(v["label"]) <= {"PASS", "PASS(weak)", "WARN", "FAIL"}
    res = summary["results"]["DEVSYN"]
    for h in ("1", "5", "20"):
        iid, allk = res["iid"][h], res["ALL"][h]
        assert iid["n"] == 2 and allk["n"] == 2
        assert sum(iid["counts"].values()) == iid["n"]
        assert sum(allk["counts"].values()) == allk["n"]
        assert allk["counts"] == iid["counts"]                # one kind: pooled equals the kind
        fp = iid["counts"]["PASS"] + iid["counts"]["PASS(weak)"]
        assert abs(iid["false_pass_rate"] - fp / 2) < 1e-12
        lo, hi = iid["false_pass_ci95"]
        assert lo <= iid["false_pass_rate"] <= hi
    assert len(summary["reading"]) == 2 * 3                   # kind iid and ALL, three horizons
    assert all("Not evidence of calibration" in line or "ANTI-CONSERVATIVE" in line for line in summary["reading"])
    assert "min_detectable_false_pass_rate" in res["iid"]["1"]
    assert (tmp_path / "summary.json").exists()
    assert set(v["noise_kind"]) == {"iid"} and set(v["kind"]) == {"continuous"}
