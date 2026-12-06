"""Regression checks for bench/run_deal_lab.py (fast: no data, no calibration)."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bench import run_deal_lab as R  # noqa: E402


def test_h2_falsified_by_pass_on_one_primary_asset():
    dr_pass = {"SPY": {"dr": 1, "price+dr": 0}, "QQQ": {"dr": 0, "price+dr": 0}}
    meas = {"SPY": {"dr": 5, "price+dr": 5}, "QQQ": {"dr": 5, "price+dr": 5}}
    h2 = R.h2_reading(dr_pass, meas, ["SPY", "QQQ"])
    assert h2["H2_dr_cells_pass"] is True
    assert h2["H2_dr_cells_pass_on_both_primary"] is False
    assert h2["H2_reading"] == "FALSIFIED"


def test_h2_pass_in_combined_arm_counts():
    dr_pass = {"SPY": {"dr": 0, "price+dr": 2}, "QQQ": {"dr": 0, "price+dr": 0}}
    meas = {"SPY": {"dr": 5, "price+dr": 5}, "QQQ": {"dr": 5, "price+dr": 5}}
    assert R.h2_reading(dr_pass, meas, ["SPY", "QQQ"])["H2_dr_cells_pass"] is True


def test_h2_no_measured_cells_is_not_evaluable_not_not_falsified():
    dr_pass = {"SPY": {"dr": 0, "price+dr": 0}, "QQQ": {"dr": 0, "price+dr": 0}}
    meas = {"SPY": {"dr": 0, "price+dr": 0}, "QQQ": {"dr": 3, "price+dr": 3}}
    h2 = R.h2_reading(dr_pass, meas, ["SPY", "QQQ"])
    assert h2["H2_dr_cells_pass"] is False
    assert h2["H2_reading"] == "NOT_EVALUABLE"


def test_h2_all_measured_no_pass_is_not_falsified():
    z = {"dr": 0, "price+dr": 0}
    m = {"dr": 4, "price+dr": 4}
    assert R.h2_reading({"SPY": z, "QQQ": z}, {"SPY": m, "QQQ": m}, ["SPY", "QQQ"])["H2_reading"] == "NOT_FALSIFIED"


def test_h9_sign_positive_on_both_without_bh_is_positive():
    h9 = {"SPY": {"cells_sign_positive": 12, "cells_sign_negative": 8, "cells_positive_bh_significant": 0},
          "QQQ": {"cells_sign_positive": 14, "cells_sign_negative": 6, "cells_positive_bh_significant": 0}}
    flags = R.h9_flags(h9, ["SPY", "QQQ"])
    assert flags["H9_positive_on_both_primary"] is True
    assert flags["H9_positive_bh_significant_on_both_primary"] is False


def test_h9_negative_on_one_asset_is_not_positive():
    h9 = {"SPY": {"cells_sign_positive": 12, "cells_sign_negative": 8, "cells_positive_bh_significant": 3},
          "QQQ": {"cells_sign_positive": 6, "cells_sign_negative": 14, "cells_positive_bh_significant": 0}}
    assert R.h9_flags(h9, ["SPY", "QQQ"])["H9_positive_on_both_primary"] is False


def test_alignment_tie_with_shift0_reports_zero():
    al = {"best_shift": -1, "match_rate": {-1: 1.0, 0: 1.0, 1: 0.24}, "path_step_seconds": 86400}
    r = R.alignment_reading(al)
    assert r["tied_best_shifts"] == [-1, 0]
    assert r["reported_shift"] == 0
    assert r["shift0_match_rate"] == 1.0


def test_alignment_clear_shift_is_kept():
    al = {"best_shift": 1, "match_rate": {-1: 0.1, 0: 0.2, 1: 0.9}, "path_step_seconds": 86400}
    assert R.alignment_reading(al)["reported_shift"] == 1


def test_prepare_workdir_keeps_holdout_lock_in_dev(tmp_path):
    wd = tmp_path / "work_X_price"
    wd.mkdir()
    (wd / R.HOLDOUT_LOCK).write_text('{"confirmation_opened": ["2026-01-01"]}')
    (wd / "null.csv").write_text("x")
    (wd / "sub").mkdir()
    (wd / "sub" / "f").write_text("y")
    R.prepare_workdir(wd, "dev")
    assert (wd / R.HOLDOUT_LOCK).exists()
    assert not (wd / "null.csv").exists()
    assert not (wd / "sub").exists()


def test_prepare_workdir_refuses_existing_run1(tmp_path):
    wd = tmp_path / "work_SPY_price"
    wd.mkdir()
    with pytest.raises(RuntimeError):
        R.prepare_workdir(wd, "run1")
    R.prepare_workdir(tmp_path / "absent", "run1")   # fresh workdir is fine


def test_fold_info_first_test_week_matches_rolling_scheme():
    # deal_lab walk_forward: first test index = train + purge + embargo = 520 + 48 + 48 = 616
    ts = pd.Series(pd.date_range("1993-01-29", periods=1800, freq="7D", tz="America/New_York"))
    info = R.fold_info(1800, ts)
    assert info["first_test_index"] == 616
    assert info["folds"] == 9
    assert info["max_test_rows"] == 9 * 130
    assert info["min_resolve_rate_for_pass"] == round(500 / info["max_test_rows"], 3)


def test_fold_info_no_folds():
    info = R.fold_info(600, pd.Series(pd.date_range("2000-01-07", periods=600, freq="7D", tz="America/New_York")))
    assert info["folds"] == 0 and info["first_test_index"] is None


def test_combined_feature_fn_is_price_then_dr_and_causal():
    rng = np.random.default_rng(0)
    n = 160
    c = 100 + np.cumsum(rng.normal(0, 1, n))
    o = c + rng.normal(0, 0.3, n)
    h = np.maximum(o, c) + np.abs(rng.normal(0, 0.5, n))
    l = np.minimum(o, c) - np.abs(rng.normal(0, 0.5, n))
    e = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1.0})
    X = R.combined_feature_fn(e)
    p = R.default_feature_fn(e)
    assert X.shape[0] == n
    assert np.allclose(X[:, : p.shape[1]], p, equal_nan=True)
    cut = 120
    Xc = R.combined_feature_fn(e.iloc[: cut + 1].reset_index(drop=True))
    assert np.allclose(Xc[cut], X[cut], equal_nan=True)
