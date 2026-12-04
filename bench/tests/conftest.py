"""Tests never read the public benchmark data (bench/data/). Use synthetic frames or tests/fixtures/ (development data,
or the committed synthetic_d1.csv when the gitignored parquet is absent)."""
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
FIX = Path(__file__).resolve().parent / "fixtures"


def pytest_configure(config):
    # Feature Lab's features/ is frozen as it ran in the benchmark. first_breakout_bar_flag.py applies `~` to
    # Python bools in an object Series, Python 3.12+ warns about that, and pytest records one
    # warning per element. Only this message is silenced.
    config.addinivalue_line("filterwarnings", "ignore:Bitwise inversion '~' on bool:DeprecationWarning")


def synthetic_daily(n=1500, seed=0, drift=0.0, vol=0.01):
    """Geometric random walk with consistent OHLC and New-York-like business dates."""
    rng = np.random.default_rng(seed)
    r = drift + vol * rng.standard_normal(n)
    close = 100 * np.exp(np.cumsum(r))
    open_ = np.r_[100.0, close[:-1]] * np.exp(0.2 * vol * rng.standard_normal(n))
    hi = np.maximum(open_, close) * np.exp(np.abs(0.5 * vol * rng.standard_normal(n)))
    lo = np.minimum(open_, close) * np.exp(-np.abs(0.5 * vol * rng.standard_normal(n)))
    dates = pd.bdate_range("2000-01-03", periods=n)
    return pd.DataFrame({"date": dates, "open": open_, "high": hi, "low": lo, "close": close,
                         "volume": rng.integers(1_000, 10_000, n).astype(float)})


@pytest.fixture
def daily():
    return synthetic_daily()


DEV_PARQUET = FIX / "dev_xauusd_D1.parquet"
SYNTHETIC_CSV = FIX / "synthetic_d1.csv"


def load_dev_frame():
    """The development gold frame if present, else the committed synthetic fixture (F3).

    dev_xauusd_D1.parquet is broker data and gitignored, so a fresh clone does not have it. BENCH_DEV_GOLD may point
    to a copy elsewhere (read in place). Otherwise synthetic_d1.csv (bench/tests/fixtures/make_synthetic_d1.py, seed
    20261130) is used: same columns and dtypes, 1578 rows, NOT gold data. df.attrs["source"] says which one was read,
    so a test that checks a property of the real gold frame can run that check only on it.
    """
    env = os.environ.get("BENCH_DEV_GOLD")
    path = Path(env) if env else DEV_PARQUET
    if path.exists():
        df = pd.read_parquet(path)
        df.attrs["source"] = "dev_xauusd_D1"
        return df
    sys.path.insert(0, str(FIX))
    try:
        from make_synthetic_d1 import load
    finally:
        sys.path.remove(str(FIX))
    df = load(SYNTHETIC_CSV)
    df.attrs["source"] = "synthetic_d1"
    return df


@pytest.fixture
def dev_gold():
    return load_dev_frame()
