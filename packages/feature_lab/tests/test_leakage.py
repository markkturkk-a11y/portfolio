import numpy as np, pandas as pd
from feature_lab.leakage import leakage_check

def causal(df):                       # EWMA — causal, must PASS
    return df["close"].ewm(span=10, adjust=False).mean()

def leaky_center(df):                 # centered rolling — uses future, must FAIL
    return df["close"].rolling(5, center=True).mean()

def leaky_global_z(df):               # z-score fit on whole series — must FAIL
    return (df["close"] - df["close"].mean()) / df["close"].std()

def test_causal_passes(ohlcv):
    r = leakage_check(causal, ohlcv, warmup=10, n_samples=100, seed=1)
    assert r.passed and r.n_mismatch == 0

def test_centered_fails(ohlcv):
    r = leakage_check(leaky_center, ohlcv, warmup=10, n_samples=100, seed=1)
    assert not r.passed and r.first_mismatch is not None

def test_global_zscore_fails(ohlcv):
    r = leakage_check(leaky_global_z, ohlcv, warmup=10, n_samples=100, seed=1)
    assert not r.passed

def test_vacuous_pass_is_guarded(ohlcv):
    # warmup beyond the data => nothing to check => must NOT pass
    r = leakage_check(causal, ohlcv, warmup=len(ohlcv) + 10, n_samples=100, seed=1)
    assert not r.passed
    assert r.n_checked == 0

def test_causal_categorical_string_passes(ohlcv):
    def cat(df):
        h = df["ts"].dt.hour
        return pd.Series(np.where(h < 12, "am", "pm"), index=df.index)
    r = leakage_check(cat, ohlcv, warmup=0, n_samples=100, seed=1)
    assert r.passed

def test_leaky_categorical_string_is_caught(ohlcv):
    def leaky_cat(df):
        base = np.where(df["ts"].dt.hour < 12, "am", "pm")
        return pd.Series(base, index=df.index).shift(-1)   # look-ahead: value at t depends on t+1
    r = leakage_check(leaky_cat, ohlcv, warmup=0, n_samples=100, seed=1)
    assert not r.passed
    assert r.first_mismatch is not None
