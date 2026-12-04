"""Statistics used by the benchmark (PROTOCOL.md section 9). numpy/scipy only, no data access."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats as st

EULER_GAMMA = 0.5772156649015329


def _clean(*arrays):
    a = [np.asarray(x, float) for x in arrays]
    m = np.all([np.isfinite(x) for x in a], axis=0)
    return [x[m] for x in a]


def spearman(x, y) -> float:
    """Rank correlation on rows where both are finite; NaN if fewer than 10 rows or a constant input."""
    x, y = _clean(x, y)
    if len(x) < 10 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return float("nan")
    return float(st.spearmanr(x, y).statistic)


def ic_by_year(dates, pred, target) -> pd.Series:
    """Rank IC of `pred` vs `target` inside each calendar year of `dates`."""
    d = pd.DataFrame({"y": pd.DatetimeIndex(dates).year, "p": np.asarray(pred, float), "t": np.asarray(target, float)})
    return d.groupby("y").apply(lambda g: spearman(g.p, g.t), include_groups=False).dropna()


def ic_summary(dates, pred, target) -> dict:
    """Mean of yearly ICs, its t over years, and the pooled IC."""
    yr = ic_by_year(dates, pred, target)
    n = len(yr)
    t = float(yr.mean() / (yr.std(ddof=1) / math.sqrt(n))) if n > 2 and yr.std(ddof=1) > 0 else float("nan")
    p = float(st.t.sf(t, n - 1)) if np.isfinite(t) else float("nan")   # one-sided: IC > 0
    return {"ic_mean": float(yr.mean()) if n else float("nan"), "ic_t": t, "p_one_sided": p, "n_years": n,
            "ic_pooled": spearman(pred, target), "share_years_pos": float((yr > 0).mean()) if n else float("nan")}


def stationary_bootstrap_idx(n: int, block: int, rng: np.random.Generator) -> np.ndarray:
    """Politis–Romano stationary bootstrap indices with mean block length `block`."""
    idx = np.empty(n, int)
    idx[0] = rng.integers(n)
    restart = rng.random(n) < 1.0 / block
    starts = rng.integers(n, size=n)
    for i in range(1, n):
        idx[i] = starts[i] if restart[i] else (idx[i - 1] + 1) % n
    return idx


def bootstrap_ci(fn, *arrays, block: int = 20, reps: int = 2000, seed: int = 0, level: float = 0.95):
    """Percentile CI of fn(*arrays) under the stationary bootstrap (rows resampled jointly)."""
    arrs = [np.asarray(a) for a in arrays]
    n = len(arrs[0]); rng = np.random.default_rng(seed)
    vals = np.array([fn(*[a[ix] for a in arrs]) for ix in (stationary_bootstrap_idx(n, block, rng) for _ in range(reps))])
    vals = vals[np.isfinite(vals)]
    lo, hi = np.quantile(vals, [(1 - level) / 2, 1 - (1 - level) / 2]) if len(vals) else (np.nan, np.nan)
    return float(lo), float(hi)


def bh(pvalues, q: float = 0.05) -> np.ndarray:
    """Benjamini–Hochberg: boolean mask of rejected nulls. NaN p-values are never rejected."""
    p = np.asarray(pvalues, float)
    out = np.zeros(len(p), bool)
    ok = np.flatnonzero(np.isfinite(p))
    if not len(ok):
        return out
    order = ok[np.argsort(p[ok])]
    m = len(ok)
    passed = p[order] <= q * np.arange(1, m + 1) / m
    if passed.any():
        out[order[: np.flatnonzero(passed).max() + 1]] = True
    return out


def newey_west_var(d: np.ndarray, lag: int) -> float:
    """HAC (Bartlett) long-run variance of the mean of d."""
    d = d - d.mean(); n = len(d)
    v = d @ d / n
    for k in range(1, lag + 1):
        v += 2 * (1 - k / (lag + 1)) * (d[k:] @ d[:-k]) / n
    return v / n


def diebold_mariano(loss_base, loss_model, lag: int) -> dict:
    """DM test that the model's loss is LOWER than the baseline's (one-sided). d = base − model."""
    a, b = _clean(loss_base, loss_model)
    d = a - b
    if len(d) < 30:
        return {"dm": float("nan"), "p_one_sided": float("nan"), "mean_gain": float("nan"), "n": len(d)}
    v = newey_west_var(d, lag)
    z = d.mean() / math.sqrt(v) if v > 0 else float("nan")
    return {"dm": float(z), "p_one_sided": float(st.norm.sf(z)) if np.isfinite(z) else float("nan"),
            "mean_gain": float(d.mean()), "n": len(d)}


def logloss(p, y, eps: float = 1e-6) -> np.ndarray:
    p = np.clip(np.asarray(p, float), eps, 1 - eps); y = np.asarray(y, float)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def brier(p, y) -> np.ndarray:
    return (np.asarray(p, float) - np.asarray(y, float)) ** 2


def auc(score, y) -> float:
    s, y = _clean(score, y)
    pos = y == 1; n1, n0 = pos.sum(), (~pos).sum()
    if n1 == 0 or n0 == 0:
        return float("nan")
    r = st.rankdata(s)
    return float((r[pos].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def sharpe(r, periods: int = 252) -> float:
    r = np.asarray(r, float); r = r[np.isfinite(r)]
    return float(r.mean() / r.std(ddof=1) * math.sqrt(periods)) if len(r) > 2 and r.std(ddof=1) > 0 else float("nan")


def max_drawdown(r) -> float:
    """Max drawdown of cumulative LOG returns (negative number, in log units)."""
    c = np.cumsum(np.nan_to_num(np.asarray(r, float)))
    return float((c - np.maximum.accumulate(c)).min()) if len(c) else float("nan")


def expected_max_sr(trial_srs, n_trials: int | None = None) -> float:
    """Expected maximum of N per-period Sharpe ratios under the null (Bailey & López de Prado 2014)."""
    s = np.asarray(trial_srs, float); s = s[np.isfinite(s)]
    n = n_trials or len(s)
    if n < 2 or len(s) < 2:
        return 0.0
    sd = s.std(ddof=1)
    return float(sd * ((1 - EULER_GAMMA) * st.norm.ppf(1 - 1 / n) + EULER_GAMMA * st.norm.ppf(1 - 1 / (n * math.e))))


def probabilistic_sr(r, sr_star: float = 0.0) -> float:
    """P(true per-period SR > sr_star) given the sample r (non-normality adjusted)."""
    r = np.asarray(r, float); r = r[np.isfinite(r)]
    n = len(r)
    if n < 30 or r.std(ddof=1) == 0:
        return float("nan")
    sr = r.mean() / r.std(ddof=1)
    g3 = st.skew(r); g4 = st.kurtosis(r, fisher=False)
    den = math.sqrt(max(1e-12, 1 - g3 * sr + (g4 - 1) / 4 * sr ** 2))
    return float(st.norm.cdf((sr - sr_star) * math.sqrt(n - 1) / den))


def deflated_sr(excess_r, trial_srs, n_trials: int | None = None) -> float:
    """Deflated Sharpe: PSR of the excess return series against the expected max SR of all trials (per-period SRs)."""
    return probabilistic_sr(excess_r, expected_max_sr(trial_srs, n_trials))


def two_prop_test(k1: int, n1: int, k2: int, n2: int) -> dict:
    """One-sided z test that rate1 > rate2."""
    if min(n1, n2) == 0:
        return {"rate1": float("nan"), "rate2": float("nan"), "z": float("nan"), "p_one_sided": float("nan")}
    p1, p2 = k1 / n1, k2 / n2; p = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    z = (p1 - p2) / se if se > 0 else float("nan")
    return {"rate1": p1, "rate2": p2, "z": z, "p_one_sided": float(st.norm.sf(z)) if np.isfinite(z) else float("nan")}
