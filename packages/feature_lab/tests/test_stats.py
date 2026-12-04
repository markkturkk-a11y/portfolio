import numpy as np, pandas as pd
from feature_lab.stats import block_permutation_pvalue, benjamini_hochberg

def test_pvalue_small_for_real_signal():
    rng = np.random.default_rng(0)
    x = pd.Series(rng.normal(size=2000))
    y = x * 0.5 + rng.normal(scale=0.5, size=2000)
    p = block_permutation_pvalue(x, y, "continuous", block=24, n_perm=200, seed=1)
    assert p < 0.05

def test_pvalue_large_for_noise():
    rng = np.random.default_rng(0)
    x = pd.Series(rng.normal(size=2000))
    y = pd.Series(rng.normal(size=2000))       # independent
    p = block_permutation_pvalue(x, y, "continuous", block=24, n_perm=200, seed=1)
    assert p > 0.05

def test_bh_flags_only_significant():
    passed = benjamini_hochberg([0.001, 0.2, 0.04, float("nan")], alpha=0.05)
    assert passed == [True, False, False, False]
