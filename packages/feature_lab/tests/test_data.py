# feature_lab/tests/test_data.py
import numpy as np, pandas as pd
from feature_lab.data import resample_m1_to_h1, load_ohlcv, market_of

def _m1(n=180):
    ts = pd.date_range("2024-01-01 00:00", periods=n, freq="1min", tz="UTC")
    close = np.arange(n, dtype=float)
    return pd.DataFrame({"ts": ts, "open": close, "high": close + 1,
                         "low": close - 1, "close": close, "volume": 1.0,
                         "symbol": "X"})

def test_resample_open_labelled():
    h1 = resample_m1_to_h1(_m1(180))          # 3 hours
    assert len(h1) == 3
    assert h1["ts"].iloc[0] == pd.Timestamp("2024-01-01 00:00", tz="UTC")  # open label
    assert h1["open"].iloc[0] == 0 and h1["close"].iloc[0] == 59           # first/last of hour 0
    assert h1["high"].iloc[0] == 60 and h1["volume"].iloc[0] == 60

def test_load_ohlcv_from_parquet(tmp_path):
    d = tmp_path / "h1" / "X"
    d.mkdir(parents=True)
    resample_m1_to_h1(_m1(120)).to_parquet(d / "2024-01.parquet", index=False)
    df = load_ohlcv("X", "h1", data_dir=str(tmp_path))
    assert list(df.columns) == ["ts", "open", "high", "low", "close", "volume", "symbol"]
    assert df.index.tolist() == list(range(len(df)))

def test_market_of():
    assert market_of("EURUSD") == "fx" and market_of("BTCUSDT") == "crypto"
