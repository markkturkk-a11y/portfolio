"""Offline tests for the Deflated Sharpe Ratio (Bailey & López de Prado 2014)."""
import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_expected_max_sharpe_grows_with_trials():
    """The expected maximum Sharpe of N random strategies GROWS with N.
    That is why a search over configurations produces false findings."""
    from dsr import expected_max_sharpe
    e10 = expected_max_sharpe(n_trials=10, var_sharpe=1.0)
    e1000 = expected_max_sharpe(n_trials=1000, var_sharpe=1.0)
    assert e1000 > e10 > 0
    # one variant -> no expected "luck"
    assert expected_max_sharpe(n_trials=1, var_sharpe=1.0) == 0.0


def test_psr_higher_sharpe_more_confident():
    """Probabilistic Sharpe: all else equal, a higher Sharpe -> a higher
    probability that the true one > the benchmark."""
    from dsr import probabilistic_sharpe
    lo = probabilistic_sharpe(sr=0.02, n=500, skew=0, kurt=3, sr_star=0)
    hi = probabilistic_sharpe(sr=0.06, n=500, skew=0, kurt=3, sr_star=0)
    assert 0 < lo < hi < 1


def test_psr_more_data_more_confident():
    from dsr import probabilistic_sharpe
    short = probabilistic_sharpe(sr=0.04, n=50, skew=0, kurt=3, sr_star=0)
    long = probabilistic_sharpe(sr=0.04, n=2000, skew=0, kurt=3, sr_star=0)
    assert long > short


def test_psr_negative_skew_and_fat_tails_hurt():
    """Negative skew and fat tails LOWER the confidence. They are exactly
    what sinks volatility sellers."""
    from dsr import probabilistic_sharpe
    clean = probabilistic_sharpe(sr=0.05, n=500, skew=0.0, kurt=3, sr_star=0)
    fat = probabilistic_sharpe(sr=0.05, n=500, skew=-1.0, kurt=10, sr_star=0)
    assert fat < clean


def test_deflated_sharpe_below_psr_when_many_trials():
    """DSR = PSR against a RAISED benchmark (the expected maximum of N
    trials). The more variants tried -> the higher the bar -> lower DSR."""
    from dsr import deflated_sharpe
    d_few = deflated_sharpe(sr=0.08, n=500, skew=0, kurt=3, n_trials=1,
                            var_sharpe=0.0004)
    d_many = deflated_sharpe(sr=0.08, n=500, skew=0, kurt=3, n_trials=500,
                             var_sharpe=0.0004)
    assert d_many < d_few
    assert 0 <= d_many <= 1 and 0 <= d_few <= 1


def test_sharpe_from_returns_annualises():
    from dsr import sharpe_ratio
    r = np.full(252, 0.001)          # constant daily return -> infinite SR
    assert sharpe_ratio(r) > 10      # almost no variance
    r2 = np.array([0.01, -0.01] * 126)
    assert abs(sharpe_ratio(r2)) < 1
