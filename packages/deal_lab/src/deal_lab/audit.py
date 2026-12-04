"""Honest evaluation of a realised trade record.

Raw PnL answers "how much did it make". It does not answer the question that
actually decides whether to keep a strategy running: **is this distinguishable
from zero, and how many trades would it take to find out?**

A forecast-based strategy can show a spectacular profit factor that rests on
a handful of trades, with one trade carrying most of the result. Read the
trade count and the concentration before the ratio.

The devices here are the same ones deal_lab uses everywhere else:
  * block bootstrap at several block lengths, the WIDEST gating, because
    consecutive trades on one instrument are not independent draws
  * concentration, because a mean carried by one observation is not a mean
  * power, so a flat result can be read as "too few trades to tell" rather
    than "no edge"
  * breakeven against realised costs, so "profitable" means after paying
"""
from __future__ import annotations

import numpy as np
from scipy import stats


def block_bootstrap_expectancy(pnl: np.ndarray, block: int, n_boot: int = 5000,
                               seed: int = 0) -> dict:
    """CI for mean PnL per trade under serial dependence."""
    n = len(pnl)
    if n == 0:
        return {}
    block = max(1, min(block, n))
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(n / block))
    starts_pool = np.arange(0, max(n - block + 1, 1))
    means = np.empty(n_boot)
    for b in range(n_boot):
        s = rng.choice(starts_pool, size=n_blocks, replace=True)
        idx = (s[:, None] + np.arange(block)[None, :]).ravel()
        idx = idx[idx < n][:n]
        means[b] = pnl[idx].mean()
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {"block": block, "point": float(pnl.mean()),
            "lo": float(lo), "hi": float(hi),
            "p_le_zero": float(np.mean(means <= 0.0))}


def widest(pnl: np.ndarray, blocks=(1, 5, 20), seed: int = 0) -> dict:
    res = {b: block_bootstrap_expectancy(pnl, b, seed=seed) for b in blocks
           if len(pnl) >= b}
    if not res:
        return {}
    gate = max(res.values(), key=lambda r: r["hi"] - r["lo"])
    return {"by_block": res, "gating": gate}


def concentration(pnl: np.ndarray) -> dict:
    """How much of the result rests on the largest few trades?"""
    if len(pnl) == 0:
        return {}
    total = float(pnl.sum())
    order = np.sort(pnl)[::-1]

    def share(k):
        # A percentage share of a NEGATIVE total is arithmetically valid and
        # semantically useless ("the best trade supplied -41% of the result").
        # Report it only when the total is positive; otherwise the meaningful
        # number is the level without those trades.
        if total <= 0 or len(order) < k:
            return float("nan")
        return float(100.0 * order[:k].sum() / total)
    return {
        "total": total,
        "top1_share_pct": share(1),
        "top3_share_pct": share(3),
        "without_top1": float(total - order[0]) if len(order) else float("nan"),
        "without_top3": float(total - order[:3].sum()) if len(order) >= 3 else float("nan"),
        "n_trades_for_half": int(np.searchsorted(
            np.cumsum(order[order > 0]), 0.5 * order[order > 0].sum()) + 1)
            if (pnl > 0).any() else 0,
    }


def power(pnl: np.ndarray, alpha: float = 0.05, target_power: float = 0.80) -> dict:
    """Minimum expectancy detectable at this sample size, and the sample size
    needed to detect the expectancy actually observed.

    Uses an effective n deflated by first-order autocorrelation, because
    treating dependent trades as independent is exactly the overconfidence
    this whole pipeline exists to avoid.
    """
    n = len(pnl)
    if n < 3:
        return {"n": n, "note": "too few trades for any power statement"}
    sd = float(pnl.std(ddof=1))
    if sd == 0:
        return {"n": n, "note": "zero variance"}
    r1 = float(np.corrcoef(pnl[:-1], pnl[1:])[0, 1]) if n > 3 else 0.0
    r1 = 0.0 if not np.isfinite(r1) else float(np.clip(r1, -0.99, 0.99))
    # Positive autocorrelation shrinks the effective sample. A NEGATIVE r1
    # measured on a few dozen noisy trades must not inflate it (r1 = -0.99
    # would make n trades count as 199n), so the deflation is one-sided.
    r_eff = max(r1, 0.0)
    n_eff = n * (1 - r_eff) / (1 + r_eff)
    n_eff = float(min(max(n_eff, 2.0), n))

    z_a = stats.norm.ppf(1 - alpha)          # one-sided
    z_b = stats.norm.ppf(target_power)
    mde = (z_a + z_b) * sd / np.sqrt(n_eff)

    obs = float(pnl.mean())
    n_needed = (((z_a + z_b) * sd / abs(obs)) ** 2) if obs != 0 else float("inf")
    return {"n": n, "autocorr_lag1": r1, "n_effective": round(n_eff, 1),
            "sd_per_trade": sd,
            "min_detectable_expectancy": float(mde),
            "observed_expectancy": obs,
            "detectable": bool(abs(obs) >= mde),
            "trades_needed_for_observed": (float(n_needed)
                                           if np.isfinite(n_needed) else None)}


def breakeven(pnl: np.ndarray) -> dict:
    """Win rate required to break even given the realised win/loss sizes."""
    w, l = pnl[pnl > 0], pnl[pnl < 0]
    if len(w) == 0 or len(l) == 0:
        return {}
    aw, al = float(w.mean()), float(abs(l.mean()))
    req = 100.0 * al / (aw + al)
    actual = 100.0 * len(w) / len(pnl)
    return {"avg_win": aw, "avg_loss": -al, "payoff_ratio": aw / al,
            "breakeven_win_rate_pct": req, "actual_win_rate_pct": actual,
            "margin_pp": actual - req}


def verdict(pw: dict, ci: dict, conc: dict) -> str:
    """One line, and it must be able to say 'we cannot tell'."""
    n = pw.get("n", 0)
    if n < 30:
        return ("INSUFFICIENT — too few trades to distinguish skill from luck "
                "at any effect size worth trading")
    g = ci.get("gating", {})
    lo, hi = g.get("lo", float("nan")), g.get("hi", float("nan"))
    if lo > 0:
        return "POSITIVE — expectancy CI excludes zero"
    if hi < 0:
        return "NEGATIVE — expectancy CI excludes zero, on the losing side"
    if pw.get("detectable"):
        return "AMBIGUOUS — point estimate exceeds the detection floor but the CI still spans zero"
    return ("NOT DISTINGUISHABLE FROM ZERO — and the sample is too small to "
            "detect an effect of the observed size")
