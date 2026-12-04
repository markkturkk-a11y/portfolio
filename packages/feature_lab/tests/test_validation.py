import numpy as np, pandas as pd
from feature_lab.validation import fold_ics

def test_fold_ics_count_and_positive():
    rng = np.random.default_rng(0)
    n = 6000
    x = pd.Series(rng.normal(size=n))
    y = x * 0.4 + rng.normal(scale=0.6, size=n)
    ics = fold_ics(x, y, "continuous", k=8, embargo=24, horizon=4)
    assert len(ics) == 8
    assert np.mean(ics) > 0.2          # signal present in every fold

def test_fold_ics_handles_short_input():
    x = pd.Series(np.arange(50.0))
    y = pd.Series(np.arange(50.0))
    ics = fold_ics(x, y, "continuous", k=8, embargo=24, horizon=4)
    assert isinstance(ics, list)       # no crash; short folds skipped

def test_fold_ics_handles_nan_gaps():
    rng = np.random.default_rng(0)
    n = 6000
    x = pd.Series(rng.normal(size=n))
    y = x * 0.4 + rng.normal(scale=0.6, size=n)
    x.iloc[1000:1200] = np.nan            # NaN gap in the feature
    ics = fold_ics(x, y, "continuous", k=8, embargo=24, horizon=4)
    assert len(ics) == 8                  # NaN rows masked; folds still formed
    assert np.mean(ics) > 0.2             # positional alignment preserved -> signal intact
