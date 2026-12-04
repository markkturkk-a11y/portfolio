import numpy as np, pandas as pd
from feature_lab.ic import information_coefficient

def test_continuous_positive_corr():
    rng = np.random.default_rng(0)
    x = pd.Series(rng.normal(size=500))
    y = x * 0.5 + rng.normal(scale=0.5, size=500)   # correlated
    ic = information_coefficient(x, y, "continuous")
    assert ic > 0.3

def test_binary_pointbiserial_sign():
    rng = np.random.default_rng(0)
    b = pd.Series(rng.integers(0, 2, size=500))
    y = pd.Series(np.where(b == 1, 1.0, -1.0) + rng.normal(scale=0.5, size=500))
    ic = information_coefficient(b, y, "binary")
    assert ic > 0.3

def test_degenerate_returns_nan():
    x = pd.Series([1.0] * 500)
    y = pd.Series(np.random.default_rng(0).normal(size=500))
    assert np.isnan(information_coefficient(x, y, "continuous"))

def test_categorical_string_degenerate_returns_nan():
    x = pd.Series(["a"] * 500)          # single category -> degenerate
    y = pd.Series(np.random.default_rng(0).normal(size=500))
    assert np.isnan(information_coefficient(x, y, "categorical"))

def test_categorical_separates_groups():
    rng = np.random.default_rng(0)
    cats = rng.choice(["a", "b"], size=600)
    x = pd.Series(cats)
    y = pd.Series(np.where(cats == "a", 1.0, -1.0) + rng.normal(scale=0.5, size=600))
    eta = information_coefficient(x, y, "categorical")
    assert 0.0 <= eta <= 1.0
    assert eta > 0.5
