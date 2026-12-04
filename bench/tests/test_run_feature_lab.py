"""Regression checks for bench/run_feature_lab.py label and FDR reconstruction (no feature_lab run; < 5 s)."""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bench import run_feature_lab as rfl  # noqa: E402


def _row(asset, batch, feat, h, verdict, p_exact, kind="continuous", reasons="", fdr_fail=False):
    return {"asset": asset, "batch": batch, "feature": feat, "kind": kind, "horizon": h, "verdict": verdict,
            "ic": 0.0, "p-value": round(p_exact, 4), "p_exact": p_exact, "reasons": reasons,
            "_fdr_fail_reason": fdr_fail}


def test_bh_all_is_asset_wide_not_per_batch():
    # D5: family = all horizons x features of the asset. One batch-B p=0.003 among 0.9s is NOT BH-significant
    # in the asset-wide family of 228 p-values (threshold for rank 1 is 0.05/228), so it must be weak.
    rows = [_row("SPY", "A", f"a{i}", 5, "FAIL", 0.9) for i in range(213)]
    rows += [_row("SPY", "B", f"b{i}", 5, "FAIL", 0.9) for i in range(14)]
    rows += [_row("SPY", "B", "dr_x", 5, "PASS", 0.003)]
    V, _, _ = rfl.finalize_verdicts(rows, 0.05)
    r = V[V.feature == "dr_x"].iloc[0]
    assert not r["bh_all"]
    assert r["label"] == "PASS(weak)"


def test_bh_all_keeps_strong_pass_non_weak():
    rows = [_row("SPY", "A", f"a{i}", 5, "FAIL", 0.9) for i in range(20)]
    rows += [_row("SPY", "B", "dr_x", 5, "PASS", 1e-6)]
    V, _, _ = rfl.finalize_verdicts(rows, 0.05)
    r = V[V.feature == "dr_x"].iloc[0]
    assert r["bh_all"] and r["label"] == "PASS"


def test_fdr_uses_unrounded_p():
    # single test: exact p 0.050004 is above alpha 0.05 (not FDR-passed) although the 4-dp value 0.05 is not.
    rows = [_row("SPY", "A", "a0", 5, "PASS", 0.050004)]
    V, mismatch, checked = rfl.finalize_verdicts(rows, 0.05)
    assert not V.loc[0, "fdr_passed"]
    # feature_lab reported PASS, which implies its FDR passed, so the reconstruction disagrees: counted
    assert (mismatch, checked) == (1, 1)


def test_fdr_mismatch_counted_in_reverse_direction():
    # WARN implies feature_lab FDR passed; reconstruction with p=0.9 says not passed -> mismatch
    rows = [_row("SPY", "A", "a0", 5, "WARN", 0.9)]
    _, mismatch, checked = rfl.finalize_verdicts(rows, 0.05)
    assert (mismatch, checked) == (1, 1)


def test_fdr_mismatch_forward_direction_and_undetermined_rows():
    rows = [_row("SPY", "A", "a0", 5, "FAIL", 0.001, reasons="IC not significant after FDR", fdr_fail=True),
            _row("SPY", "A", "a1", 5, "FAIL", 0.9, reasons="degenerate or too many NaN (1.00)")]
    _, mismatch, checked = rfl.finalize_verdicts(rows, 0.05)
    # row 0: feature_lab FDR failed, reconstruction says p=0.001 passes -> mismatch; row 1 undetermined -> not checked
    assert (mismatch, checked) == (1, 1)


def test_pvalue_written_check():
    assert rfl.same_written_p(0.123449, 0.1234)
    assert not rfl.same_written_p(0.1236, 0.1234)
    assert rfl.same_written_p(float("nan"), None)
    assert not rfl.same_written_p(0.5, None)
    assert not rfl.same_written_p(float("nan"), 0.5)
