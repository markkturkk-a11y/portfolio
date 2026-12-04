"""The controls must not become the thing they are controlling for.

A control column handed to both models is only sound if it cannot, by itself,
create or destroy dLL. These check the two ways that could go wrong.
"""
from __future__ import annotations

import numpy as np

from deal_lab import models as M


def test_control_with_zero_features_still_gives_zero_dLL():
    """With controls present but NO features, the full model is the reduced
    model, so dLL must be exactly 0. If this drifts, the control is leaking
    into the comparison rather than sitting on both sides of it."""
    rng = np.random.default_rng(0)
    n = 8000
    y = rng.integers(0, 2, n).astype(float)
    w = np.ones(n)
    off = np.full(n, 0.05)
    C = rng.normal(size=(n, 1))
    X = np.zeros((n, 0))
    tr, te = np.arange(6000), np.arange(6000, n)
    res = M.fit_reduced_full(X[tr], y[tr], w[tr], off[tr],
                             X[te], y[te], w[te], off[te], lam=1.0,
                             C_tr=C[tr], C_te=C[te])
    assert abs(res["dLL"]) < 1e-9, f"dLL={res['dLL']:.3e} with controls but no features"


def test_control_absorbs_an_effect_that_runs_through_it():
    """If the only signal in the features is the control itself, controlling
    for it must remove the measured dLL. This is the property the resolution
    propensity control relies on."""
    rng = np.random.default_rng(1)
    n = 20000
    c = rng.normal(size=n)
    # target driven ONLY by c
    p = 1.0 / (1.0 + np.exp(-(0.8 * c)))
    y = (rng.random(n) < p).astype(float)
    X = c.reshape(-1, 1) + rng.normal(0, 0.01, (n, 1))   # feature ~= the control
    C = c.reshape(-1, 1)
    w = np.ones(n)
    off = np.zeros(n)
    tr, te = np.arange(15000), np.arange(15000, n)

    uncontrolled = M.fit_reduced_full(X[tr], y[tr], w[tr], off[tr],
                                      X[te], y[te], w[te], off[te], lam=1.0)
    controlled = M.fit_reduced_full(X[tr], y[tr], w[tr], off[tr],
                                    X[te], y[te], w[te], off[te], lam=1.0,
                                    C_tr=C[tr], C_te=C[te])
    assert uncontrolled["dLL"] > 0.05, (
        f"fixture is broken: uncontrolled dLL only {uncontrolled['dLL']:.4f}")
    assert controlled["dLL"] < 0.01 * uncontrolled["dLL"], (
        f"control failed to absorb its own effect: {controlled['dLL']:.5f} vs "
        f"{uncontrolled['dLL']:.5f}")
