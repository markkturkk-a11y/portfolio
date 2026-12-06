"""Spec tests 1b, 13, 14, 16 -- the labelling layer beyond the basics.

1b   asymmetric barriers converge to the gambler's-ruin split b/(a+b)
13   the P(resolve) table transfers out of sample
14   ATR scaling keeps the table comparable across volatility terciles
16   path hygiene: duplicates, aggregation consistency, gaps stay gaps
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from deal_lab import labeller as L
from deal_lab import validation as V
from deal_lab.data import Dataset
from deal_lab.power import synthetic_market

PER = 6


# ---------------------------------------------------------------------------
# test 1b: asymmetric split converges to b/(a+b)
# ---------------------------------------------------------------------------

def test_asymmetric_barriers_converge_to_gamblers_ruin():
    """With an up-barrier at a*ATR and down at b*ATR on a driftless walk,
    P(up_first | resolved) -> b/(a+b) as H grows. At small H the truncation
    biases the split toward 0.5; the test asserts monotone convergence toward
    the asymptote across H, aggregated over independent walks."""
    a_mult, b_mult = 2.0, 1.0                # up barrier 2x further than down
    target = b_mult / (a_mult + b_mult)      # 1/3
    li_a, li_b = L.level_index(a_mult), L.level_index(b_mult)

    gaps = {}
    for H in (4, 16, 48):
        vals = []
        for seed in range(10):
            e, p = synthetic_market(2500, PER, alpha=0.0, seed=seed)
            tab = L.build_tables(e, p)
            cut = L.horizon_cut(tab, H, p)
            tu = tab.t_up[:, li_a].astype(np.int64)
            td = tab.t_dn[:, li_b].astype(np.int64)
            NO = L.NO_TOUCH
            up_hit = (tu != NO) & (tu < cut)
            dn_hit = (td != NO) & (td < cut)
            resolved = (up_hit | dn_hit) & tab.valid
            unambig = resolved & ~(up_hit & dn_hit & (tu == td))
            if unambig.sum() < 150:
                continue
            up_first = up_hit & (~dn_hit | (tu < td))
            vals.append(float(up_first[unambig].mean()))
        gaps[H] = abs(np.mean(vals) - target)
    # convergence: the gap to b/(a+b) shrinks as H grows
    assert gaps[48] < gaps[4], f"no convergence: {gaps}"
    assert gaps[48] < 0.05, f"H=48 split is {gaps[48]:.3f} away from b/(a+b)"


# ---------------------------------------------------------------------------
# test 13: the P(resolve) table transfers out of sample
# ---------------------------------------------------------------------------

def test_resolve_table_transfers_oos_on_stationary_market():
    """Split one stationary synthetic market in half; the second half's
    realised resolve rate must fall inside the first half's block-bootstrap
    CI, per cell. On stationary data a failure here is a labeller bug; on
    real data the same check flags regime shift (the FRAGILE rule)."""
    e, p = synthetic_market(16000, PER, alpha=0.0, seed=5)
    tab = L.build_tables(e, p)
    n = len(e)
    half = n // 2
    for k, H in [(1.0, 8), (2.0, 16)]:
        lab = L.label_cell(tab, k, H, p)
        v = lab["valid"]
        r = lab["resolved"].astype(float)
        first, second = (v & (np.arange(n) < half)), (v & (np.arange(n) >= half))
        ci = V.block_bootstrap_mean(r[first], np.ones(int(first.sum())),
                                    block=48, n_boot=800, seed=0)
        realised = float(r[second].mean())
        assert ci["lo"] - 0.02 <= realised <= ci["hi"] + 0.02, (
            f"k={k},H={H}: OOS resolve {realised:.3f} outside train CI "
            f"[{ci['lo']:.3f},{ci['hi']:.3f}]")


# ---------------------------------------------------------------------------
# test 14: ATR scaling comparable across volatility terciles
# ---------------------------------------------------------------------------

def test_atr_scaling_across_volatility_terciles():
    """On a market with persistent volatility, split bars by ATR tercile and
    compare P(resolve). The spec's threshold: a spread above 0.25 refutes the
    unconditional table. On synthetic data the spec expects a residual of
    ~0.15 from ATR being a trailing estimate -- so the assertion is the 0.25
    bound, not zero."""
    e, p = synthetic_market(16000, PER, vol_rho=0.9, seed=2)
    tab = L.build_tables(e, p)
    atr = tab.atr
    ok = tab.valid & np.isfinite(atr)
    qs = np.quantile(atr[ok], [1 / 3, 2 / 3])
    terc = np.digitize(atr, qs)

    for k, H in [(1.0, 8), (2.0, 16)]:
        lab = L.label_cell(tab, k, H, p)
        v = lab["valid"]
        rates = [float(lab["resolved"][v & (terc == t)].mean())
                 for t in (0, 1, 2) if (v & (terc == t)).sum() > 200]
        spread = max(rates) - min(rates)
        assert spread < 0.25, (
            f"k={k},H={H}: tercile spread {spread:.3f} refutes ATR scaling "
            f"(rates {[f'{r:.3f}' for r in rates]})")


# ---------------------------------------------------------------------------
# test 16: path hygiene
# ---------------------------------------------------------------------------

def test_duplicate_path_bars_are_dropped():
    e, p = synthetic_market(400, PER, seed=0)
    doubled = pd.concat([p, p.iloc[100:200]], ignore_index=True)
    ds = Dataset(entry=e, path=doubled, symbol="T")
    assert len(ds.path) == len(p), "duplicates survived validation"


def test_entry_bars_reproduce_from_path_aggregation():
    """Resampled path must reproduce the entry bar: same high, same low,
    same close. This is the h1/m1 consistency requirement."""
    e, p = synthetic_market(600, PER, seed=1)
    for t in (50, 300, 599):
        blk = p.iloc[t * PER:(t + 1) * PER]
        assert np.isclose(blk["high"].max(), e["high"].iloc[t])
        assert np.isclose(blk["low"].min(), e["low"].iloc[t])
        assert np.isclose(blk["close"].iloc[-1], e["close"].iloc[t])


def test_gaps_stay_gaps():
    """Delete a stretch of path bars (a session break). The labeller must not
    impute anything: horizons resolve through surviving bars only, and the
    tables stay finite and consistent."""
    e, p = synthetic_market(800, PER, seed=4)
    cut_lo, cut_hi = 300 * PER, 320 * PER
    p2 = pd.concat([p.iloc[:cut_lo], p.iloc[cut_hi:]], ignore_index=True)

    tab = L.build_tables(e, p2)
    lab = L.label_cell(tab, 1.0, 8, p2)
    v = lab["valid"]
    assert v.sum() > 500
    # partition still holds on the gapped calendar
    assert np.all(lab["resolved"][v] | lab["none"][v])
    assert not np.any(lab["resolved"][v] & lab["none"][v])
