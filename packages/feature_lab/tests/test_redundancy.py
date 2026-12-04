import numpy as np, pandas as pd
from feature_lab.redundancy import redundancy

def test_detects_duplicate():
    rng = np.random.default_rng(0)
    base = pd.Series(rng.normal(size=500))
    ref = pd.DataFrame({"a": base * 2 + 0.01, "b": rng.normal(size=500)})
    r = redundancy(base, ref)
    assert r["most_correlated"] == "a"
    assert r["max_abs_corr"] > 0.99

def test_empty_reference():
    r = redundancy(pd.Series([1.0, 2, 3]), pd.DataFrame())
    assert r == {"max_abs_corr": 0.0, "most_correlated": None}

def test_detects_negative_correlation():
    rng = np.random.default_rng(1)
    base = pd.Series(rng.normal(size=500))
    ref = pd.DataFrame({
        "pos_weak": rng.normal(size=500),
        "neg_strong": -3.0 * base + rng.normal(scale=0.05, size=500),
    })
    r = redundancy(base, ref)
    assert r["most_correlated"] == "neg_strong"
    assert r["max_abs_corr"] > 0.99
