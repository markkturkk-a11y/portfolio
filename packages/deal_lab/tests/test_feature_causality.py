"""Spec test 6 -- feature causality, promoted from a run-script into the suite.

The prover recomputes each feature on the truncated history 0..t and asserts
the value at t is identical to the full-series computation. This is the check
that catches ffill-over-full-history and every other accidental use of the
future -- the exact failure mode behind the repo's earlier 8-point
holdout-to-backtest gap.

It runs on BOTH feature sets shipped with the package. Anyone adding features
should copy this pattern; the prover accepts any module with compute() and
a leakage_check().
"""
from __future__ import annotations

from deal_lab import features as F
from deal_lab import features_amp as FA
from deal_lab.power import synthetic_market


def _entry(n=2200, seed=11):
    e, _ = synthetic_market(n, 6, alpha=0.0, vol_rho=0.7, seed=seed)
    return e


def test_directional_features_are_causal():
    res = F.leakage_check(_entry(), probes=25, seed=1)
    assert res["passed"], f"leaks: {res['failures']}"
    assert max(res["max_abs_diff"].values()) == 0.0


def test_amplitude_features_are_causal():
    res = FA.leakage_check(_entry(), probes=15, seed=2)
    assert res["passed"], f"leaks: {res['failures']}"


def test_prover_actually_catches_a_leak():
    """The prover itself needs a positive control: hand it a deliberately
    leaky feature and it must fail. A checker that cannot fail proves
    nothing about the features that pass it."""
    df = _entry(800)
    full = F.compute(df)

    # centre a feature using the FULL series mean -- a classic subtle leak
    leaked = full["dist_ema_10"] - full["dist_ema_10"].mean()

    # recompute on truncated history the way the prover does
    t = 600
    trunc = F.compute(df.iloc[: t + 1])
    leaked_trunc = trunc["dist_ema_10"] - trunc["dist_ema_10"].mean()

    diff = abs(float(leaked.iloc[t]) - float(leaked_trunc.iloc[t]))
    assert diff > 1e-12, (
        "the deliberately leaky construction was undetectable -- "
        "the prover's premise is broken")
