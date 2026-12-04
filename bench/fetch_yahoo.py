"""Download daily bars from the Yahoo Finance chart API (free, no key) and write a hashed snapshot.

    python fetch_yahoo.py            # run1: data/raw/<sym>.json, data/<SYM>_D1.parquet, data/SNAPSHOT.json
    python fetch_yahoo.py --run run2 # run2: data/raw/<sym>.json, data/<SYM>_D1.parquet, data/SNAPSHOT_run2.json

Only data-quality checks are printed (rows, dates, duplicates, NaN, OHLC consistency, gaps) — no return statistics
(PROTOCOL.md section 1, PROTOCOL_run2.md section 1). run2 also applies the sample-start rule of PROTOCOL_run2.md
section 1 (a quality rule on high == low, no prices compared over time) and records each asset's first test year."""
import argparse
import hashlib
import json
import time
import urllib.request
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
RAW = HERE / "data" / "raw"
END = "2026-10-30"                                   # last session used (PROTOCOL.md)
SYMBOLS = {                                          # file name -> (yahoo symbol, first date, last date)
    "SPY": ("SPY", "1993-01-29", END),
    "QQQ": ("QQQ", "1999-03-10", END),
    "GSPC62": ("^GSPC", "1962-01-02", "1993-01-28"),
    "VIX": ("^VIX", "1990-01-02", END),              # only for bug injection I4
}
END2 = "2026-11-13"                                  # last session used by run2 (PROTOCOL_run2.md)
SYMBOLS2 = {                                         # run2: non-US indices, not used in development (PROTOCOL_run2.md)
    "N225": ("^N225", "1965-01-05", END2),
    "GDAXI": ("^GDAXI", "1987-12-30", END2),
    "FTSE": ("^FTSE", "1984-01-03", END2),
}
BAD_SHARE_MAX = 0.01                                 # run2 sample-start rule: share of high == low sessions per year
MIN_SESSIONS = 200                                   # ... and at least this many sessions in each full year
TRAIN_YEARS = 8                                      # first test year = sample start year + 8
URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}"
       "&interval=1d&events=div%2Csplit&includeAdjustedClose=true")


def fetch(sym, first, end=END):
    p1 = int(pd.Timestamp(first, tz="America/New_York").timestamp()) - 7 * 86400   # may be negative (pre-1970)
    p2 = int(pd.Timestamp(end, tz="America/New_York").timestamp()) + 2 * 86400
    req = urllib.request.Request(URL.format(sym=urllib.request.quote(sym), p1=p1, p2=p2), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def to_frame(raw):
    res = json.loads(raw)["chart"]["result"][0]
    tz = res["meta"]["exchangeTimezoneName"]
    q = res["indicators"]["quote"][0]
    d = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"], "volume": q["volume"]})
    d["adjclose"] = res["indicators"].get("adjclose", [{}])[0].get("adjclose", [None] * len(d))
    d.insert(0, "date", pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(tz).normalize().tz_localize(None))
    return d


def sample_start(d, last_year):
    """run2 rule (PROTOCOL_run2.md section 1): the first year Y such that every full year from Y to last_year - 1 has
    at least MIN_SESSIONS sessions and at most BAD_SHARE_MAX of them with high == low. Only bar shape is used."""
    y = d.date.dt.year
    per = pd.DataFrame({"n": y.value_counts(), "bad": (d.high <= d.low).groupby(y).sum()}).sort_index()
    ok = (per.n >= MIN_SESSIONS) & (per.bad / per.n <= BAD_SHARE_MAX)
    ok.loc[ok.index >= last_year] = True                                   # the last, partial year is not judged
    bad_years = [int(v) for v in ok.index[~ok]]
    return (max(bad_years) + 1 if bad_years else int(per.index.min())), per


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", default="run1", choices=["run1", "run2"])
    run = ap.parse_args().run
    symbols, end = (SYMBOLS, END) if run == "run1" else (SYMBOLS2, END2)
    RAW.mkdir(parents=True, exist_ok=True)
    snap = {"source": "Yahoo Finance chart API v8", "end": end, "fetched_utc": pd.Timestamp.now("UTC").isoformat(), "files": {}}
    for name, (sym, first, last) in symbols.items():
        raw = fetch(sym, first, end); (RAW / f"{name}.json").write_bytes(raw); time.sleep(1)
        d = to_frame(raw)
        d = d[(d.date >= first) & (d.date <= last)].reset_index(drop=True)
        extra = {}
        if run == "run2":
            extra["nan_rows_before_rule"] = int(d[["open", "high", "low", "close"]].isna().any(axis=1).sum())
            d = d.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
            start, per = sample_start(d, int(pd.Timestamp(end).year))
            extra |= {"downloaded_first": str(d.date.iloc[0].date()), "sample_start_year": start,
                     "first_test_year": start + TRAIN_YEARS,
                     "years_failing_rule": [int(v) for v in per.index if v < start],
                     "high_eq_low_by_year": {int(k): int(v) for k, v in per.bad.items()}}
            d = d[d.date.dt.year >= start].reset_index(drop=True)
        nan = int(d[["open", "high", "low", "close"]].isna().any(axis=1).sum())
        d = d.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
        bad = int(((d.low > d[["open", "close"]].min(axis=1) + 1e-9) | (d.high < d[["open", "close"]].max(axis=1) - 1e-9)).sum())
        flat = int(((d.high == d.low)).sum())
        gaps = int((d.date.diff().dt.days > 5).sum())
        out = HERE / "data" / f"{name}_D1.parquet"; d.to_parquet(out, index=False)
        csv = d.to_csv(index=False, float_format="%.6f").encode()
        snap["files"][name] = dict(symbol=sym, rows=len(d), first=str(d.date.iloc[0].date()), last=str(d.date.iloc[-1].date()),
                                   dup_dates=int(d.date.duplicated().sum()), nan_rows_dropped=nan, ohlc_inconsistent=bad,
                                   high_eq_low=flat, gaps_gt5d=gaps, sha256_csv=hashlib.sha256(csv).hexdigest(), **extra)
        print(name, snap["files"][name])
    (HERE / "data" / ("SNAPSHOT.json" if run == "run1" else "SNAPSHOT_run2.json")).write_text(json.dumps(snap, indent=1))


if __name__ == "__main__":
    main()
