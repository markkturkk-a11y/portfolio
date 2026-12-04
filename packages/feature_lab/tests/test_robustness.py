import numpy as np, pandas as pd
from feature_lab.robustness import regime_ics

def _data(n=8760):
    rng = np.random.default_rng(0)
    ts = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    x = pd.Series(rng.normal(size=n))
    y = x * 0.4 + rng.normal(scale=0.6, size=n)
    return x, y, pd.Series(ts)

def test_fx_buckets_present():
    x, y, ts = _data()
    r = regime_ics(x, y, "continuous", ts, "fx")
    assert set(r["by_time"]).issubset({"asia", "london", "ny", "other"})
    assert "2024" in r["by_year"]

def test_crypto_hour_buckets():
    x, y, ts = _data()
    r = regime_ics(x, y, "continuous", ts, "crypto")
    assert set(r["by_time"]) == {"h00_05", "h06_11", "h12_17", "h18_23"}
