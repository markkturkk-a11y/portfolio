"""Walk-forward, overlap weights, offsets, block bootstrap, FDR.

Everything here exists to stop the measurement flattering itself:
  * rolling (not expanding) folds, length-matched to realistic history
  * purge + embargo, because a label at bar t reaches H bars into the future
  * average-uniqueness weights, because nominal n is fiction under overlap
  * block bootstrap at three block lengths, the WIDEST of which gates
  * Benjamini-Hochberg within pre-registered families
"""
from __future__ import annotations

import numpy as np
from scipy.special import logit

H_MAX = 48


# --------------------------------------------------------------------------
# folds
# --------------------------------------------------------------------------

def walk_forward(n: int, train: int, test: int, purge: int = H_MAX,
                 embargo: int = H_MAX):
    """Rolling windows. Training stops purge+embargo bars before the test
    window so no training label's outcome reaches into the test period."""
    folds = []
    start = 0
    while True:
        tr_end = start + train
        te_start = tr_end + purge + embargo
        te_end = te_start + test
        if te_end > n:
            break
        tr_idx = np.arange(start, tr_end - purge)
        te_idx = np.arange(te_start, te_end)
        folds.append((tr_idx, te_idx))
        start += test
    return folds


# --------------------------------------------------------------------------
# sample weights (Lopez de Prado average uniqueness)
# --------------------------------------------------------------------------

def exit_bars(t_up, t_dn, cut, H, sub_per_entry: int,
              no_touch: int | None = None) -> np.ndarray:
    """How many entry bars each label actually stayed open, capped at H.

    ``no_touch`` is the tables' "never touched" sentinel (``LabelTables.no_touch``);
    by default the maximum of the input dtype.
    """
    t_up = np.asarray(t_up)
    if no_touch is None:
        no_touch = int(np.iinfo(t_up.dtype).max) if t_up.dtype.kind in "iu" else 32767
    BIG = np.int64(np.iinfo(np.int64).max // 4)
    t_up = t_up.astype(np.int64)
    t_dn = np.asarray(t_dn, dtype=np.int64)
    tu = np.where((t_up != no_touch) & (t_up < cut), t_up, BIG)
    td = np.where((t_dn != no_touch) & (t_dn < cut), t_dn, BIG)
    first = np.minimum(tu, td).astype(np.float64)
    span = np.ceil(first / sub_per_entry)
    span = np.where(np.isfinite(span) & (span <= H), span, H)
    return np.maximum(span, 1).astype(np.int64)


def average_uniqueness(span: np.ndarray, n: int) -> np.ndarray:
    """w_i = mean over label i's span of 1/(concurrent labels at that bar)."""
    conc = np.zeros(n + 2, dtype=np.float64)
    np.add.at(conc, np.arange(n), 1.0)
    np.add.at(conc, np.minimum(np.arange(n) + span, n + 1), -1.0)
    conc = np.cumsum(conc)[:n]
    conc = np.maximum(conc, 1.0)
    inv = 1.0 / conc
    cum = np.concatenate([[0.0], np.cumsum(inv)])
    ends = np.minimum(np.arange(n) + span, n)
    u = (cum[ends] - cum[np.arange(n)]) / np.maximum(span, 1)
    u = np.where(np.isfinite(u) & (u > 0), u, 1.0 / H_MAX)
    return u / u.mean()


# --------------------------------------------------------------------------
# offset: empirical cell rate shrunk toward the structural null of 0.5
# --------------------------------------------------------------------------

def eb_shrinkage_m(rates: np.ndarray, counts: np.ndarray, anchor: float = 0.5) -> float:
    """Method-of-moments empirical Bayes. A principled procedure, not a knob."""
    ok = counts > 30
    if ok.sum() < 3:
        return 100.0
    p, n = rates[ok], counts[ok]
    s2_obs = float(np.mean((p - anchor) ** 2))
    s2_bin = float(np.mean(anchor * (1 - anchor) / n))
    tau2 = max(s2_obs - s2_bin, 1e-6)
    return float(np.clip(anchor * (1 - anchor) / tau2, 1.0, 1e5))


def rolling_offset(y_up: np.ndarray, usable: np.ndarray, H: int,
                   window: int = 750, m: float = 200.0,
                   anchor: float = 0.5) -> np.ndarray:
    """Causal drift-tracking offset: logit of the recent realised base rate.

    Phase 0 found corr(dLL, train->test base-rate drift) = +0.659, i.e. a
    constant offset cannot follow a moving base rate and the feature model
    was collecting credit for tracking it. Giving BOTH the reduced and the
    full model this offset removes that channel, so what dLL measures is what
    market state adds ON TOP OF drift.

    Causality: the label at bar j is only known H bars later, so bar i may
    only use labels from bars <= i-H-1. Nothing inside the window can contain
    an outcome that has not happened yet at decision time.
    """
    n = len(y_up)
    m_arr = (usable & np.isfinite(y_up)).astype(np.float64)
    y_arr = np.where(m_arr > 0, y_up, 0.0)

    cum_y = np.concatenate([[0.0], np.cumsum(y_arr)])
    cum_m = np.concatenate([[0.0], np.cumsum(m_arr)])

    idx = np.arange(n)
    hi = np.clip(idx - H - 1, 0, n)          # last bar whose outcome is known
    lo = np.clip(hi - window, 0, n)

    s = cum_y[hi] - cum_y[lo]
    c = cum_m[hi] - cum_m[lo]

    p = (s + m * anchor) / (c + m)
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return logit(p)


def cell_offset(n_up: int, n_cell: int, m: float, anchor: float = 0.5) -> float:
    """logit of the shrunk cell rate. Constant within a cell by construction:
    with symmetric barriers geometry cannot prefer a side, so the anchor is
    the structural null and any departure is a measured finding, not an input."""
    p = (n_up + m * anchor) / (n_cell + m)
    p = float(np.clip(p, 1e-6, 1 - 1e-6))
    return float(logit(p))


# --------------------------------------------------------------------------
# block bootstrap
# --------------------------------------------------------------------------

def block_bootstrap_mean(d: np.ndarray, w: np.ndarray, block: int,
                         n_boot: int = 2000, seed: int = 0):
    """CI for a weighted mean under serial dependence.

    A binomial CI on 1e5 overlapping samples would read +/-0.3pp and be
    catastrophically overconfident against a 1-3pp effect, so intervals never
    come from closed-form formulas here.
    """
    n = len(d)
    if n < 2 * block or n == 0:
        block = max(1, n // 4) or 1
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(n / block))
    starts_pool = np.arange(0, max(n - block + 1, 1))
    means = np.empty(n_boot)
    for b in range(n_boot):
        s = rng.choice(starts_pool, size=n_blocks, replace=True)
        idx = (s[:, None] + np.arange(block)[None, :]).ravel()
        idx = idx[idx < n][:n]
        ww = w[idx]
        means[b] = np.sum(ww * d[idx]) / max(np.sum(ww), 1e-12)
    point = float(np.sum(w * d) / max(np.sum(w), 1e-12))
    lo, hi = np.percentile(means, [2.5, 97.5])
    p_one_sided = float(np.mean(means <= 0.0))   # H0: no improvement
    return {"point": point, "lo": float(lo), "hi": float(hi),
            "p_value": p_one_sided, "block": int(block)}


def widest_ci(d: np.ndarray, w: np.ndarray, blocks=(H_MAX, 168, 720),
              n_boot: int = 2000, seed: int = 0):
    """Report at three block lengths; the WIDEST is the one that gates.
    A result surviving only at the shortest block is reported as such."""
    res = {}
    for b in blocks:
        res[f"block_{b}"] = block_bootstrap_mean(d, w, b, n_boot, seed)
    widest = max(res.values(), key=lambda r: r["hi"] - r["lo"])
    return {"by_block": res, "gating": widest}


# --------------------------------------------------------------------------
# multiplicity
# --------------------------------------------------------------------------

def benjamini_hochberg(pvals: np.ndarray, alpha: float = 0.05) -> np.ndarray:
    """Returns a boolean mask of rejections at FDR alpha."""
    p = np.asarray(pvals, dtype=float)
    n = len(p)
    if n == 0:
        return np.zeros(0, dtype=bool)
    order = np.argsort(p)
    thresh = alpha * (np.arange(1, n + 1) / n)
    passed = p[order] <= thresh
    rej = np.zeros(n, dtype=bool)
    if passed.any():
        kmax = np.max(np.nonzero(passed)[0])
        rej[order[: kmax + 1]] = True
    return rej
