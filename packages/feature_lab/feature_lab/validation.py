from __future__ import annotations
import numpy as np, pandas as pd
from .ic import information_coefficient

MIN_FOLD_SAMPLES = 30

def fold_ics(feature: pd.Series, target: pd.Series, kind: str,
             k: int, embargo: int, horizon: int) -> list[float]:
    mask = feature.notna() & target.notna()
    idx = np.flatnonzero(mask.to_numpy())
    if len(idx) < k:
        return []
    ics: list[float] = []
    for fold in np.array_split(idx, k):
        if len(fold) > 2 * embargo:
            fold = fold[embargo: len(fold) - embargo]
        sel = fold[::horizon]
        if len(sel) < MIN_FOLD_SAMPLES:
            continue
        ic = information_coefficient(feature.iloc[sel], target.iloc[sel], kind)
        if not np.isnan(ic):
            ics.append(ic)
    return ics
