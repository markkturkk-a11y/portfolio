"""Deterministic synthetic daily OHLCV frame for the bench tests (F3, bench/post/PREREG_followups_2026-11-30.md).

The development fixture dev_xauusd_D1.parquet is broker data and is gitignored, so a fresh clone does not have it.
This script writes synthetic_d1.csv with the same columns and dtypes (date datetime64[ms]; open, high, low, close,
volume float64) and a similar length (1578 rows). It is NOT gold data: it is a GARCH(1,1) random walk with a small
drift, overnight gaps and consistent OHLC bars, rounded to cents. conftest.dev_gold falls back to it when the parquet
is absent.

    python bench/tests/fixtures/make_synthetic_d1.py           # (re)write synthetic_d1.csv
    python bench/tests/fixtures/make_synthetic_d1.py --check   # exit 1 if the committed CSV differs from a rebuild

Standard library + numpy only. Seed 20261130 (fixed by the pre-registration).
"""
import io
import sys
from pathlib import Path

import numpy as np

SEED = 20261130
N = 1578
START = "2019-09-18"
OUT = Path(__file__).resolve().parent / "synthetic_d1.csv"


def business_days(start, n):
    d = np.datetime64(start, "D")
    out = []
    while len(out) < n:
        if np.is_busday(d):
            out.append(d)
        d += np.timedelta64(1, "D")
    return out


def build_csv_text(seed=SEED, n=N):
    rng = np.random.default_rng(seed)
    # GARCH(1,1) daily log returns; unconditional vol about 1% (gold-like), persistent clustering.
    omega, alpha, beta = 2.0e-6, 0.08, 0.90
    var = omega / (1 - alpha - beta)
    z = rng.standard_normal(n)
    r = np.empty(n)
    for t in range(n):
        r[t] = 3.0e-4 + np.sqrt(var) * z[t]
        var = omega + alpha * (r[t] - 3.0e-4) ** 2 + beta * var
    close = 1500.0 * np.exp(np.cumsum(r))
    sig = np.abs(r) + 0.004
    gap = 0.0017 * rng.standard_normal(n)
    open_ = np.r_[1500.0, close[:-1]] * np.exp(gap)
    up = np.abs(rng.standard_normal(n)) * 0.45 * sig
    dn = np.abs(rng.standard_normal(n)) * 0.45 * sig
    high = np.maximum(open_, close) * np.exp(up)
    low = np.minimum(open_, close) * np.exp(-dn)
    o, h, l, c = (np.round(x, 2) for x in (open_, high, low, close))
    h = np.maximum.reduce([h, o, c])
    l = np.minimum.reduce([l, o, c])
    vol = np.round(80_000 * np.exp(0.35 * rng.standard_normal(n)) * (1 + 20 * np.abs(r)))
    buf = io.StringIO()
    buf.write("date,open,high,low,close,volume\n")
    for d, a, b, e, f, v in zip(business_days(START, n), o, h, l, c, vol):
        buf.write(f"{d},{a:.2f},{b:.2f},{e:.2f},{f:.2f},{v:.0f}\n")
    return buf.getvalue()


def load(path=OUT):
    """Read the CSV with the dtypes of the development parquet."""
    import pandas as pd
    df = pd.read_csv(path, dtype={c: "float64" for c in ("open", "high", "low", "close", "volume")})
    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[ms]")
    return df


def main(argv):
    text = build_csv_text()
    if "--check" in argv:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == text
        print("synthetic_d1.csv matches a rebuild" if same else "synthetic_d1.csv DIFFERS from a rebuild")
        return 0 if same else 1
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print(f"wrote {OUT} ({text.count(chr(10)) - 1} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
