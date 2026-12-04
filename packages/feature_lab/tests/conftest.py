import numpy as np, pandas as pd, pytest

@pytest.fixture
def ohlcv():
    """Deterministic random-walk H1 canonical frame, 2000 bars UTC."""
    rng = np.random.default_rng(0)
    n = 2000
    ts = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    close = 100 + np.cumsum(rng.normal(0, 0.1, n))
    high = close + np.abs(rng.normal(0, 0.05, n))
    low = close - np.abs(rng.normal(0, 0.05, n))
    open_ = close - rng.normal(0, 0.05, n)
    vol = rng.uniform(1, 10, n)
    return pd.DataFrame({"ts": ts, "open": open_, "high": high, "low": low,
                         "close": close, "volume": vol, "symbol": "TEST"})
