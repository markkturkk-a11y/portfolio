# feature_lab/feature_lab/data.py
from __future__ import annotations
import glob, time, json
from pathlib import Path
import pandas as pd

CANON = ["ts", "open", "high", "low", "close", "volume", "symbol"]
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
AGG = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}

def market_of(symbol: str) -> str:
    return "fx" if symbol == "EURUSD" else "crypto"

def _canonicalize(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts")
    return df[CANON].reset_index(drop=True)

def resample_m1(m1: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Resample m1 OHLCV to any coarser rule (e.g. '5min', '1h', '1D', '1W-FRI').
    Same causal aggregation as resample_m1_to_h1 (open=first, high=max, low=min,
    close=last, volume=sum over each closed-left, label-left bucket)."""
    m = m1.copy()
    m["ts"] = pd.to_datetime(m["ts"], utc=True)
    sym = m["symbol"].iloc[0]
    out = (m.set_index("ts").resample(rule, label="left", closed="left")
           .agg(AGG).dropna(subset=["open"]))
    out["symbol"] = sym
    return _canonicalize(out.reset_index())

def resample_m1_to_h1(m1: pd.DataFrame) -> pd.DataFrame:
    return resample_m1(m1, "1h")

def load_ohlcv(symbol: str, tf: str, data_dir: str | None = None) -> pd.DataFrame:
    root = Path(data_dir or DATA_DIR)
    files = sorted(glob.glob(str(root / tf / symbol / "*.parquet")))
    if not files:
        raise FileNotFoundError(f"no parquet for {tf}/{symbol} under {root}")
    return _canonicalize(pd.concat([pd.read_parquet(f) for f in files], ignore_index=True))

# ---- public network fetcher (not unit-tested) ----
def fetch_bybit(symbol: str, years: int = 2, data_dir: str | None = None) -> None:
    import urllib.request, urllib.parse
    root = Path(data_dir or DATA_DIR)
    now = int(time.time() * 1000)
    start = now - years * 365 * 24 * 3600 * 1000
    rows, end = [], now
    while end > start:
        q = urllib.parse.urlencode({"category": "linear", "symbol": symbol,
                                    "interval": "1", "end": end, "limit": 1000})
        with urllib.request.urlopen(
                f"https://api.bybit.com/v5/market/kline?{q}", timeout=30) as r:
            lst = json.load(r)["result"]["list"]
        if not lst:
            break
        rows.extend(lst)
        oldest = int(lst[-1][0])
        if oldest >= end:
            break
        end = oldest - 1
        time.sleep(0.06)
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close",
                                     "volume", "turnover"])
    df["ts"] = pd.to_datetime(df["ts"].astype("int64"), unit="ms", utc=True)
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = df[c].astype(float)
    df["symbol"] = symbol
    _write_monthly(_canonicalize(df), "m1", symbol, root)
    _rebuild_h1(symbol, root)

def _write_monthly(df: pd.DataFrame, tf: str, symbol: str, root: Path) -> None:
    d = root / tf / symbol
    d.mkdir(parents=True, exist_ok=True)
    for (yr, mo), g in df.groupby([df["ts"].dt.year, df["ts"].dt.month]):
        g.reset_index(drop=True).to_parquet(d / f"{yr:04d}-{mo:02d}.parquet", index=False)

def _rebuild_h1(symbol: str, root: Path) -> None:
    m1 = load_ohlcv(symbol, "m1", data_dir=str(root))
    _write_monthly(resample_m1_to_h1(m1), "h1", symbol, root)
