"""Daily frames and weekly bars (PROTOCOL.md sections 1–2).

Daily frame contract: RangeIndex; columns date (naive New York session date, strictly increasing), open, high, low,
close, volume (float). Row i is "known at the close of session i"."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parents[1] / "data"
COLS = ["date", "open", "high", "low", "close", "volume"]


def check_daily(df: pd.DataFrame) -> pd.DataFrame:
    missing = set(COLS) - set(df.columns)
    if missing:
        raise ValueError(f"missing columns {missing}")
    d = df[COLS + [c for c in df.columns if c not in COLS]].copy()
    d["date"] = pd.to_datetime(d["date"])
    if d["date"].dt.tz is not None:
        raise ValueError("date must be a naive session date")
    if not d["date"].is_monotonic_increasing or d["date"].duplicated().any():
        raise ValueError("dates must be strictly increasing")
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = d[c].astype(float)
    return d.reset_index(drop=True)


def load_daily(name: str, root: Path | None = None) -> pd.DataFrame:
    """bench/data/<name>_D1.parquet (public benchmark data: only for the single run, never in tests)."""
    return check_daily(pd.read_parquet(Path(root or DATA) / f"{name}_D1.parquet"))


def weekly(df: pd.DataFrame) -> pd.DataFrame:
    """Weekly bars from daily sessions, weeks ending Friday. week_end = date of the LAST session of that week:
    the bar is complete only at that session's close."""
    d = check_daily(df)
    key = d["date"].dt.to_period("W-FRI")
    g = d.groupby(key, sort=True)
    w = pd.DataFrame({"week_end": g["date"].max(), "open": g["open"].first(), "high": g["high"].max(),
                      "low": g["low"].min(), "close": g["close"].last(), "volume": g["volume"].sum(),
                      "n_days": g["date"].size()})
    return w.reset_index(drop=True)


def weekly_asof(df: pd.DataFrame, wk: pd.DataFrame, cols=None) -> pd.DataFrame:
    """For every daily row: values of the last COMPLETED week (week_end <= that row's date), prefixed 'w_'.
    On a week's last session the week counts as complete (known at that close)."""
    d = check_daily(df)
    cols = cols or [c for c in wk.columns if c != "week_end"]
    pos = np.searchsorted(wk["week_end"].to_numpy(), d["date"].to_numpy(), side="right") - 1
    out = pd.DataFrame(index=d.index)
    for c in cols:
        v = wk[c].to_numpy(dtype=float)
        out["w_" + c] = np.where(pos >= 0, v[np.clip(pos, 0, None)], np.nan)
    return out


def to_feature_lab_frame(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """feature_lab contract: ts (tz-aware UTC), open, high, low, close, volume, symbol. ts = 16:00 New York of the
    session date (the time the daily bar is complete)."""
    d = check_daily(df)
    ts = (d["date"] + pd.Timedelta(hours=16)).dt.tz_localize("America/New_York").dt.tz_convert("UTC")
    return pd.DataFrame({"ts": ts, "open": d.open, "high": d.high, "low": d.low, "close": d.close,
                         "volume": d.volume, "symbol": symbol})
