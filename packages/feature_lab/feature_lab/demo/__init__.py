"""Demo data and features for `featurecheck demo` (synthetic data, no download needed).

demo_d1.csv is bench/tests/fixtures/synthetic_d1.csv (a seeded GARCH random walk, not market data) with a
symbol column; examples/make_demo_data.py rebuilds it.
"""
from pathlib import Path

import pandas as pd

DEMO_DIR = Path(__file__).resolve().parent
CSV = DEMO_DIR / "demo_d1.csv"
FEATURES_DIR = DEMO_DIR / "features"
SYMBOL = "DEMO"
TF = "d1"


def write_data_root(root) -> Path:
    """Write the demo CSV in Feature Lab's layout, <root>/d1/DEMO/demo.parquet, and return root."""
    root = Path(root)
    df = pd.read_csv(CSV)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    d = root / TF / SYMBOL
    d.mkdir(parents=True, exist_ok=True)
    df.to_parquet(d / "demo.parquet", index=False)
    return root
