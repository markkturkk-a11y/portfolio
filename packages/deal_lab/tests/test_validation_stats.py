"""Spec tests 5, 9, 10, 19 -- the statistical machinery itself.

These four were the largest gaps in the suite: the property test on
purge/embargo, the hand-checkable case for overlap weights, the coverage of
the block-bootstrap CI, and the guarantee that no training artefact depends
on the test fold.
"""
from __future__ import annotations

import numpy as np
import pytest

from deal_lab import models as M
from deal_lab import validation as V

# ---------------------------------------------------------------------------
# test 5: purge/embargo as a property over random fold layouts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(6))
def test_no_training_label_reaches_the_test_window(seed):
    """A label opened at bar t is resolved by bar t+H. For every training
    index t, the entire interval [t, t+H] must end before the test window
    starts. Checked over randomized fold geometries, not one fixed layout."""
    rng = np.random.default_rng(seed)
    n = int(rng.integers(2_000, 12_000))
    train = int(rng.integers(400, n // 2))
    test = int(rng.integers(200, max(n // 4, 201)))
    H = int(rng.integers(8, 64))

    folds = V.walk_forward(n, train=train, test=test, purge=H, embargo=H)
    assert folds, "layout produced no folds"
    for tr_idx, te_idx in folds:
        assert tr_idx.max() + H < te_idx.min(), (
            f"label horizon crosses into test: last train bar {tr_idx.max()} "
            f"+ H={H} >= first test bar {te_idx.min()}")
        # test windows must not overlap each other either
    starts = [te.min() for _, te in folds]
    ends = [te.max() for _, te in folds]
    for i in range(1, len(folds)):
        assert starts[i] > ends[i - 1]


# ---------------------------------------------------------------------------
# test 9: overlap weights on a case small enough to verify by hand
# ---------------------------------------------------------------------------

def test_average_uniqueness_hand_case():
    """Five bars; labels at bars 0..4, each spanning 2 bars (its own and the
    next). Concurrency is 1 at bar 0, then 2 for bars 1..4, and the label at
    bar 4 runs past the end where concurrency is 1 again.

        label 0 covers bars {0,1}: uniqueness = (1/1 + 1/2)/2 = 0.75
        labels 1..3 cover {i,i+1}: uniqueness = (1/2 + 1/2)/2 = 0.50
        label 4 covers {4}: clipped at the boundary -> 1/2 over its span

    Weights are then normalised to mean 1, so the RATIOS are what to check:
    label 0 carries 1.5x the weight of labels 1..3."""
    span = np.full(5, 2, dtype=np.int64)
    w = V.average_uniqueness(span, n=5)
    assert w.shape == (5,)
    assert np.isclose(w.mean(), 1.0)
    assert np.isclose(w[0] / w[1], 0.75 / 0.5), f"got ratio {w[0]/w[1]:.3f}"
    assert np.allclose(w[1], w[2]) and np.allclose(w[2], w[3])


def test_average_uniqueness_no_overlap_is_uniform():
    """Span of 1 bar each: nothing overlaps, so every weight is equal."""
    w = V.average_uniqueness(np.ones(50, dtype=np.int64), n=50)
    assert np.allclose(w, 1.0)


# ---------------------------------------------------------------------------
# test 10: block-bootstrap CI coverage on a synthetic null
# ---------------------------------------------------------------------------

def test_block_bootstrap_coverage_on_ar1_null():
    """Nominal 95% must be roughly 95% under the kind of serial dependence
    the block bootstrap exists for. AR(1) with rho=0.5, mean 0: count how
    often the CI covers the true mean across independent replications.

    With 60 replications the binomial 99% band around 0.95 is ~[0.86, 1.0];
    a naive iid interval on this data would cover ~85% and fail the floor."""
    rng = np.random.default_rng(7)
    rho, n, reps = 0.5, 400, 60
    covered = 0
    for r in range(reps):
        eps = rng.normal(0, 1, n)
        x = np.empty(n)
        x[0] = eps[0]
        for i in range(1, n):
            x[i] = rho * x[i - 1] + eps[i]
        ci = V.block_bootstrap_mean(x, np.ones(n), block=25, n_boot=400,
                                    seed=r)
        if ci["lo"] <= 0.0 <= ci["hi"]:
            covered += 1
    rate = covered / reps
    assert rate >= 0.86, (
        f"coverage {rate:.2f} is below the 99% binomial floor for nominal "
        f"95% -- the interval is overconfident under dependence")


# ---------------------------------------------------------------------------
# test 19: train-only artefacts
# ---------------------------------------------------------------------------

def test_artifacts_are_invariant_to_test_fold_permutation():
    """Everything fitted on the training fold -- the offset, the selected
    lambda, the fitted coefficients -- must be byte-identical when the TEST
    fold is shuffled. Any change means test data leaked into training."""
    rng = np.random.default_rng(3)
    n_tr, n_te, p = 3_000, 800, 5
    Xtr = rng.normal(size=(n_tr, p))
    ytr = (rng.random(n_tr) < 0.5).astype(float)
    wtr = np.ones(n_tr)
    off_tr = np.zeros(n_tr)

    Xte = rng.normal(size=(n_te, p))
    yte = (rng.random(n_te) < 0.5).astype(float)
    wte = np.ones(n_te)
    off_te = np.zeros(n_te)

    lam = M.select_lambda(Xtr, ytr, wtr, off_tr, np.arange(n_tr))
    r1 = M.fit_reduced_full(Xtr, ytr, wtr, off_tr, Xte, yte, wte, off_te, lam)

    perm = rng.permutation(n_te)
    lam2 = M.select_lambda(Xtr, ytr, wtr, off_tr, np.arange(n_tr))
    r2 = M.fit_reduced_full(Xtr, ytr, wtr, off_tr, Xte[perm], yte[perm],
                            wte[perm], off_te[perm], lam2)

    assert lam == lam2, "lambda selection saw the test fold"
    np.testing.assert_array_equal(r1["beta"], r2["beta"])
    assert r1["b0_full"] == r2["b0_full"]
    assert r1["b0_reduced"] == r2["b0_reduced"]
    # the aggregate test loss is permutation-invariant too
    assert np.isclose(r1["ll_full"], r2["ll_full"])
    assert np.isclose(r1["dLL"], r2["dLL"])
