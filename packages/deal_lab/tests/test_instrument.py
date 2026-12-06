"""Instrument calibration -- the gate that must pass before any real verdict.

Spec section 7: "On synthetic data with no conditional signal, the OOS dLL
distribution must centre at <=0. This asks whether the instrument reads zero
on nothing. Given this repo's history, it must pass BEFORE any run on real
data -- otherwise a positive result means nothing."

These run through deal_lab.phase0.run_cell, the same function the real runs
use. Calibrating a different code path would prove nothing.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from deal_lab import features as F
from deal_lab import labeller as L
from deal_lab import models as M
from deal_lab import phase0 as P

SEC_H1, SEC_SUB = 3600, 900
PER = SEC_H1 // SEC_SUB


def synthetic_market(n_h1: int, seed: int, drift: float = 0.0):
    """A driftless (or gently drifting) random walk with NO conditional signal:
    the next step is independent of anything the features can see."""
    rng = np.random.default_rng(seed)
    n_sub = n_h1 * PER
    steps = rng.normal(drift, 1.0, n_sub)
    price = 5000.0 + np.cumsum(steps)
    t0 = pd.Timestamp("2020-01-01", tz="UTC")

    sub = pd.DataFrame({
        "ts": [t0 + pd.Timedelta(seconds=i * SEC_SUB) for i in range(n_sub)],
        "open": price, "close": price,
        "high": price + np.abs(rng.normal(0, 0.3, n_sub)),
        "low": price - np.abs(rng.normal(0, 0.3, n_sub)),
        "volume": rng.uniform(50, 150, n_sub),
    })
    rows = []
    for b in range(n_h1):
        blk = sub.iloc[b * PER:(b + 1) * PER]
        rows.append({
            "ts": t0 + pd.Timedelta(seconds=b * SEC_H1),
            "open": blk["open"].iloc[0], "high": blk["high"].max(),
            "low": blk["low"].min(), "close": blk["close"].iloc[-1],
            "volume": blk["volume"].sum(),
        })
    return pd.DataFrame(rows), sub


def test_zero_features_gives_exactly_zero_dLL():
    """Test 7: with no features the full model must reproduce the reduced
    model, hence dLL = 0 exactly. Stated against the reduced model, never
    against sigma(offset)."""
    rng = np.random.default_rng(0)
    n = 4000
    y = rng.integers(0, 2, n).astype(float)
    w = np.ones(n)
    off = np.full(n, 0.1)
    X = np.zeros((n, 0))
    tr, te = np.arange(3000), np.arange(3000, n)
    res = M.fit_reduced_full(X[tr], y[tr], w[tr], off[tr],
                             X[te], y[te], w[te], off[te], lam=1.0)
    assert abs(res["dLL"]) < 1e-9, f"dLL={res['dLL']:.3e} with zero features"


def test_pure_noise_features_do_not_manufacture_edge():
    """Test 7 (second half): noise features must give dLL ~ 0, not > 0."""
    rng = np.random.default_rng(1)
    n = 20000
    y = rng.integers(0, 2, n).astype(float)
    w = np.ones(n)
    off = np.zeros(n)
    X = rng.normal(size=(n, 7))
    tr, te = np.arange(15000), np.arange(15000, n)
    res = M.fit_reduced_full(X[tr], y[tr], w[tr], off[tr],
                             X[te], y[te], w[te], off[te], lam=1.0)
    assert res["dLL"] < 5e-4, f"noise features produced dLL={res['dLL']:.3e}"


def test_symmetric_null_base_rate_is_fair():
    """Test 1a on the synthetic market actually used for calibration.

    Aggregated ACROSS independent realisations, not within one. A single
    random walk has a realised in-sample drift (12k steps of sigma=1 wander
    by ~110), and its resolved rows overlap heavily, so a binomial SE computed
    within one realisation is exactly the overconfident interval spec 5.5
    warns about. Independent seeds are the honest replication unit here.
    """
    p_ups = []
    for seed in range(12):
        h1, sub = synthetic_market(3000, seed=seed)
        tab = L.build_tables(h1, sub)
        lab = L.label_cell(tab, 2.0, 24, sub)
        m = lab["resolved"] & lab["valid"] & ~lab["ambiguous"]
        if m.sum() > 500:
            p_ups.append(float(lab["y_up"][m].mean()))

    p_ups = np.array(p_ups)
    assert len(p_ups) >= 8
    mean = float(p_ups.mean())
    se = float(p_ups.std(ddof=1) / np.sqrt(len(p_ups)))
    print(f"\n  P(up|resolved) across {len(p_ups)} markets: "
          f"mean={mean:.4f} se={se:.4f} range=[{p_ups.min():.3f}, {p_ups.max():.3f}]")
    assert abs(mean - 0.5) < 4 * se, (
        f"labeller is directionally biased: mean P(up|resolved)={mean:.4f} "
        f"across independent markets, {abs(mean-0.5)/se:.1f} sigma from fair")


def test_rolling_offset_is_causal():
    """The drift-tracking offset must not see any label whose outcome is not
    yet known. A label at bar j resolves H bars later, so bar i may only use
    labels from bars <= i-H-1. If this leaks, the drift control becomes a
    leak and every dLL computed with it is worthless.
    """
    from deal_lab import validation as V

    rng = np.random.default_rng(4)
    n, H = 3000, 8
    y = rng.integers(0, 2, n).astype(float)
    usable = rng.random(n) < 0.8

    base = V.rolling_offset(y, usable, H)

    # perturb the future and confirm nothing before the cutoff moves
    cut = 1500
    y2 = y.copy()
    y2[cut:] = 1.0 - y2[cut:]
    perturbed = V.rolling_offset(y2, usable, H)

    safe = slice(0, cut + H + 1)
    np.testing.assert_allclose(
        base[safe], perturbed[safe], atol=0, rtol=0,
        err_msg="rolling offset changed at bars whose window predates the edit")


def test_rolling_offset_tracks_a_moving_base_rate():
    """It must actually move when the base rate moves -- an offset that is
    constant in disguise would control nothing."""
    from deal_lab import validation as V

    n, H = 4000, 8
    rng = np.random.default_rng(5)
    p = np.concatenate([np.full(n // 2, 0.35), np.full(n - n // 2, 0.65)])
    y = (rng.random(n) < p).astype(float)
    off = V.rolling_offset(y, np.ones(n, bool), H, window=500, m=50.0)

    early = off[1000:1800].mean()
    late = off[3000:3800].mean()
    assert late > early + 0.5, (
        f"offset failed to track a 30pp base-rate shift: {early:.3f} -> {late:.3f}")


def test_dLL_null_distribution_centres_at_or_below_zero():
    """TEST 8 -- THE GATE.

    Run the real phase-0 machinery over several cells and seeds of a market
    with no conditional signal. The OOS dLL distribution must centre at <=0.
    A positive centre would mean the pipeline manufactures edge from noise,
    and every downstream verdict would be worthless.
    """
    dlls = []
    for seed in (0, 1, 2):
        h1, sub = synthetic_market(9000, seed=seed)
        tab = L.build_tables(h1, sub)
        X = F.compute(h1).to_numpy(dtype=np.float64)
        for k, H in [(1.0, 8), (2.0, 24), (3.0, 48)]:
            r = P.run_cell(tab, sub, X, k, H, sub_per_h1=PER,
                           train=3000, test=1000, seed=seed, boosted=None)
            if r.get("status") == "OK":
                dlls.extend(r["dLL_folds"])

    dlls = np.array(dlls)
    assert len(dlls) >= 12, f"only {len(dlls)} null measurements collected"
    mean, med = float(dlls.mean()), float(np.median(dlls))
    se = float(dlls.std(ddof=1) / np.sqrt(len(dlls)))

    print(f"\n  null dLL: n={len(dlls)} mean={mean:+.6f} median={med:+.6f} "
          f"se={se:.6f} frac>0={np.mean(dlls > 0):.2f}")

    # centred at or below zero, allowing 2 standard errors of slack
    assert mean <= 2 * se, (
        f"NULL IS BIASED UP: mean dLL={mean:+.6f} vs 2se={2*se:.6f}. "
        f"The instrument manufactures edge from noise; no real verdict is valid.")
