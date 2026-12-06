"""The driver refuses to skip a gate (audit 2026-10 findings 3, 4, 6).

1.0 let phase0() pass cells with no calibration at all, counted tickers when
correlation_structure() was skipped, and never applied the BH correction the
spec prescribes. Each of those made a PASS easier than the rules say.
"""
from __future__ import annotations

import pandas as pd
import pytest

from deal_lab import CalibrationRequired, Dataset, Study
from deal_lab import phase0 as P
from deal_lab.power import Calibration

from conftest import frames_from_path, random_walk

CELLS = [(1.0, 8), (2.0, 24)]


def _ds(symbol, seed, n=5000):
    e, p = frames_from_path(random_walk(n * 6, seed=seed, per=6), 3600, 600, wiggle=0.01,
                            seed=seed)
    return Dataset(e, p, symbol)


def _fake_calibration(threshold=-1.0, eligible=True):
    null = pd.DataFrame({"k": [k for k, _ in CELLS], "H": [h for _, h in CELLS],
                         "n": 20, "null_mean": 0.0, "null_p95": threshold,
                         "nominal_fpr": 0.05, "eligible": eligible})
    return Calibration(null=null, curve=pd.DataFrame())


@pytest.fixture
def study(tmp_path):
    st = Study([_ds("A", 1), _ds("B", 2)], workdir=tmp_path, cells=CELLS,
               train=2000, test=600)
    st.carve_holdout(months=1)
    return st


def test_phase0_refuses_without_calibration(study):
    with pytest.raises(CalibrationRequired):
        study.phase0(verbose=False)
    with pytest.raises(CalibrationRequired):
        study.controls(verbose=False)


def test_uncalibrated_exploration_never_passes(study):
    df = study.phase0(verbose=False, allow_uncalibrated=True)
    assert not df["pass"].any()
    assert not df["calibrated"].any()
    v = study.verdict(df)
    assert v["verdict"] == "UNCALIBRATED"


def test_verdict_measures_independence_itself(study):
    """Two copies of the same market are one direction, not two."""
    st = Study([study.datasets[0], Dataset(study.datasets[0].entry, study.datasets[0].path, "A2")],
               workdir=study.workdir / "dup", cells=CELLS, train=2000, test=600)
    st.carve_holdout(months=1)
    st.calibration = _fake_calibration()
    df = st.phase0(verbose=False)
    assert st.effective_directions is None
    v = st.verdict(df)
    assert v["effective_directions"] == pytest.approx(1.0, abs=1e-6)


def test_pass_requires_the_fdr_flag(study):
    study.calibration = _fake_calibration(threshold=-1.0)
    df = study.phase0(verbose=False)
    assert {"fdr", "family", "pass"} <= set(df.columns)
    ok = df[df["status"] == "OK"]
    # every pass is FDR-significant; a fake threshold of -1 does not override it
    assert (ok.loc[ok["pass"], "fdr"]).all()
    # on a market with no signal, BH leaves nothing significant
    assert not ok["fdr"].any()


def test_ineligible_or_missing_cells_never_pass():
    assert not P.cell_pass(0.01, 0.001, 1.0, 0.0, eligible=False, fdr_significant=True)
    assert not P.cell_pass(0.01, 0.001, 1.0, float("nan"), eligible=True, fdr_significant=True)
    assert not P.cell_pass(0.01, 0.001, 1.0, 0.0, eligible=True, fdr_significant=False)
    assert not P.cell_pass(0.01, 0.001, 0.5, 0.0, eligible=True, fdr_significant=True)
    assert P.cell_pass(0.01, 0.001, 0.7, 0.0, eligible=True, fdr_significant=True)


def test_fdr_runs_within_each_family():
    ks = [0.5, 1.0, 2.0, 3.0]
    p = [0.01, 0.9, 0.02, 0.03]
    # exploratory family {0.01, 0.9}: 0.01 <= 0.05*1/2 -> significant
    # primary family {0.02, 0.03}: 0.03 <= 0.05 -> both significant
    assert list(P.fdr_flags(ks, p)) == [True, False, True, True]
    # pooled into one family of four, 0.03 would need <= 0.0375: still yes; but
    # 0.02 and 0.01 the same -- the split matters for larger families
    assert P.family_of(1.5) == "exploratory"


def test_calibrate_refuses_before_the_carve(tmp_path):
    from deal_lab import HoldoutViolation
    st = Study([_ds("A", 1)], workdir=tmp_path, cells=CELLS)
    with pytest.raises(HoldoutViolation):
        st.calibrate(n_null=1)
