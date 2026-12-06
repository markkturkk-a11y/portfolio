"""Deflated Sharpe Ratio (Bailey & López de Prado, 2014).

The observed Sharpe is inflated for three reasons: (1) we tried many
variants and picked the best one, and the "expected maximum" of N random
trials is already positive; (2) fat tails and negative skew make the
estimate less reliable; (3) the sample is short. DSR deflates Sharpe for
all of this and gives the PROBABILITY that true Sharpe > the raised
benchmark.

This is the formula for the vigilance we applied by hand: it would have
automatically flagged "+85% from a leak" and survivorship-inflated
numbers as overfitting.
"""
from __future__ import annotations

import math

# approximations of Phi and Phi^-1 without scipy
def _norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _norm_ppf(p):
    """Inverse normal (Acklam), accurate enough for DSR."""
    if p <= 0:
        return -1e9
    if p >= 1:
        return 1e9
    a = [-3.969683028665376e+01, 2.209460984245205e+02,
         -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02,
         -1.556989798598866e+02, 6.680131188771972e+01,
         -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01,
         -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01,
         2.445134137142996e+00, 3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
               ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
                ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / \
           (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


EULER = 0.5772156649015329


def expected_max_sharpe(n_trials, var_sharpe):
    """Expected maximum Sharpe of N independent random strategies whose
    estimates have variance var_sharpe. Grows with N -> the "luck bar"."""
    if n_trials <= 1:
        return 0.0
    sd = math.sqrt(var_sharpe)
    e1 = _norm_ppf(1 - 1.0 / n_trials)
    e2 = _norm_ppf(1 - 1.0 / (n_trials * math.e))
    return sd * ((1 - EULER) * e1 + EULER * e2)


def probabilistic_sharpe(sr, n, skew, kurt, sr_star=0.0):
    """P(true Sharpe > sr_star), adjusted for skew/tails/length.
    sr and sr_star are in the same units (per observation period)."""
    denom = math.sqrt(max(1e-12,
                          1 - skew * sr + (kurt - 1) / 4.0 * sr * sr))
    z = (sr - sr_star) * math.sqrt(max(1, n - 1)) / denom
    return _norm_cdf(z)


def deflated_sharpe(sr, n, skew, kurt, n_trials, var_sharpe):
    """DSR = PSR against the raised benchmark (the expected maximum)."""
    sr_star = expected_max_sharpe(n_trials, var_sharpe)
    return probabilistic_sharpe(sr, n, skew, kurt, sr_star)


def sharpe_ratio(returns):
    """Sharpe from a return series (per observation period, not annualized)."""
    import numpy as np
    r = np.asarray(returns, float)
    r = r[np.isfinite(r)]
    sd = r.std()
    return float(r.mean() / sd) if sd > 0 else 0.0


def moments(returns):
    """(sharpe, skew, kurtosis, n) to feed into DSR."""
    import numpy as np
    r = np.asarray(returns, float)
    r = r[np.isfinite(r)]
    n = len(r)
    sd = r.std()
    if sd == 0 or n < 4:
        return 0.0, 0.0, 3.0, n
    sr = r.mean() / sd
    sk = float(((r - r.mean()) ** 3).mean() / sd ** 3)
    ku = float(((r - r.mean()) ** 4).mean() / sd ** 4)
    return sr, sk, ku, n
