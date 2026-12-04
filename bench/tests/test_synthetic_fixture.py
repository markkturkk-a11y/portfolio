"""F3: the committed synthetic_d1.csv is what make_synthetic_d1.py builds, and it has the parquet's schema."""
import sys
from pathlib import Path

import numpy as np

FIX = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(FIX))
import make_synthetic_d1 as M  # noqa: E402
sys.path.remove(str(FIX))


def test_committed_csv_equals_rebuild():
    assert (FIX / "synthetic_d1.csv").read_text(encoding="utf-8") == M.build_csv_text()


def test_schema_and_ohlc_consistency():
    df = M.load()
    assert list(df.columns) == ["date", "open", "high", "low", "close", "volume"]
    assert str(df["date"].dtype) == "datetime64[ms]"
    assert all(df[c].dtype == np.float64 for c in ("open", "high", "low", "close", "volume"))
    assert len(df) == 1578 and df["date"].is_monotonic_increasing and df["date"].is_unique
    assert (df["high"] >= df[["open", "close"]].max(axis=1)).all()
    assert (df["low"] <= df[["open", "close"]].min(axis=1)).all()
    assert (df["low"] > 0).all() and (df["volume"] > 0).all()
