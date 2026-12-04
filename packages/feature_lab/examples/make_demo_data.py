"""Build the demo dataset that `featurecheck demo` uses, from the benchmark's synthetic test fixture.

Source: bench/tests/fixtures/synthetic_d1.csv (1578 synthetic business days, a GARCH(1,1) random walk written by
bench/tests/fixtures/make_synthetic_d1.py with a fixed seed). It is not market data. This script only renames
`date` to `ts` and adds `symbol = "DEMO"`:

    feature_lab/demo/demo_d1.csv

It is shipped as CSV; `featurecheck demo` writes it to Feature Lab's parquet layout in a temporary folder.

    python packages/feature_lab/examples/make_demo_data.py           # (re)write the CSV
    python packages/feature_lab/examples/make_demo_data.py --check   # exit 1 if the committed CSV differs
"""
import sys
from pathlib import Path

import pandas as pd

PKG = Path(__file__).resolve().parents[1]
SRC = PKG.parents[1] / "bench" / "tests" / "fixtures" / "synthetic_d1.csv"
OUT = PKG / "feature_lab" / "demo" / "demo_d1.csv"


def build() -> str:
    df = pd.read_csv(SRC, dtype=str).rename(columns={"date": "ts"})
    df["symbol"] = "DEMO"
    return df[["ts", "open", "high", "low", "close", "volume", "symbol"]].to_csv(index=False, lineterminator="\n")


if __name__ == "__main__":
    new = build()
    if "--check" in sys.argv:
        same = OUT.read_text(encoding="utf-8") == new
        print("demo data matches the fixture" if same else "demo data DIFFERS from the fixture")
        sys.exit(0 if same else 1)
    OUT.write_text(new, encoding="utf-8", newline="\n")
    rows = new.strip().splitlines()[1:]
    print(f"wrote {OUT.relative_to(PKG)}: {len(rows)} rows, {rows[0][:10]} to {rows[-1][:10]}")
