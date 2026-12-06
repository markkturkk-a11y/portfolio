# feature_lab/tests/test_datahash.py
import numpy as np, pandas as pd
from feature_lab.datahash import (content_sha256, hash_all, write_lock, verify)


def _h1(n=200, seed=0, symbol="X"):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    close = 100 + np.cumsum(rng.normal(0, 0.1, n))
    return pd.DataFrame({"ts": ts, "open": close, "high": close + 1,
                         "low": close - 1, "close": close, "volume": 1.0,
                         "symbol": symbol})


def _write_source(root, tf, symbol, df, chunks=1):
    d = root / tf / symbol
    d.mkdir(parents=True)
    for i, idx in enumerate(np.array_split(np.arange(len(df)), chunks)):
        df.iloc[idx].reset_index(drop=True).to_parquet(d / f"part-{i}.parquet", index=False)


def test_hash_is_deterministic():
    df = _h1()
    assert content_sha256(df) == content_sha256(df.copy())


def test_hash_ignores_file_partitioning(tmp_path):
    # same content split across 1 vs 5 parquet files -> identical hash
    df = _h1()
    _write_source(tmp_path / "a", "h1", "X", df, chunks=1)
    _write_source(tmp_path / "b", "h1", "X", df, chunks=5)
    ha = hash_all(str(tmp_path / "a"))["h1/X"]["sha256"]
    hb = hash_all(str(tmp_path / "b"))["h1/X"]["sha256"]
    assert ha == hb


def test_hash_ignores_datetime_resolution(tmp_path):
    # µs- vs ns-resolution timestamps for the same instants -> identical hash
    df = _h1()
    us = df.assign(ts=df["ts"].dt.as_unit("us"))
    ns = df.assign(ts=df["ts"].dt.as_unit("ns"))
    assert content_sha256(us) == content_sha256(ns)


def test_discovers_all_sources(tmp_path):
    _write_source(tmp_path, "h1", "X", _h1(seed=1))
    _write_source(tmp_path, "h1", "Y", _h1(seed=2))
    _write_source(tmp_path, "m1", "X", _h1(seed=3))
    keys = set(hash_all(str(tmp_path)))
    assert keys == {"h1/X", "h1/Y", "m1/X"}


def test_verify_detects_tampering(tmp_path):
    _write_source(tmp_path, "h1", "X", _h1(seed=1))
    lock = tmp_path / "data.lock.json"
    write_lock(str(tmp_path), str(lock))
    ok, diffs = verify(str(tmp_path), str(lock))
    assert ok and diffs == []

    # tamper one value, rewrite the single source, re-verify -> mismatch
    tampered = _h1(seed=1)
    tampered.loc[10, "close"] += 0.5
    import shutil
    shutil.rmtree(tmp_path / "h1" / "X")
    _write_source(tmp_path, "h1", "X", tampered)
    ok2, diffs2 = verify(str(tmp_path), str(lock))
    assert not ok2
    assert any("[differ" in d for d in diffs2)


def test_verify_missing_lock(tmp_path):
    ok, diffs = verify(str(tmp_path), str(tmp_path / "nope.json"))
    assert not ok and "lock file not found" in diffs[0]
