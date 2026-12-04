from __future__ import annotations
import numpy as np, pandas as pd
from .ic import information_coefficient

def _fx_session(hour: int) -> str:
    if 0 <= hour < 8:  return "asia"
    if 8 <= hour < 13: return "london"
    if 13 <= hour < 21: return "ny"
    return "other"

def _crypto_bucket(hour: int) -> str:
    return ["h00_05", "h06_11", "h12_17", "h18_23"][min(hour // 6, 3)]

def _group_ics(feature, target, kind, labels) -> dict[str, float]:
    out = {}
    for key in pd.unique(labels):
        m = labels == key
        ic = information_coefficient(feature[m.values], target[m.values], kind)
        out[str(key)] = None if np.isnan(ic) else round(float(ic), 4)
    return out

def regime_ics(feature: pd.Series, target: pd.Series, kind: str,
               ts: pd.Series, market: str) -> dict:
    ts = pd.to_datetime(ts, utc=True)
    year = ts.dt.year.astype(str)
    bucket_fn = _fx_session if market == "fx" else _crypto_bucket
    tbucket = ts.dt.hour.map(bucket_fn)
    return {"by_year": _group_ics(feature, target, kind, year),
            "by_time": _group_ics(feature, target, kind, tbucket)}
