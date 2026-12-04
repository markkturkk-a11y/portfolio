from __future__ import annotations
import numpy as np, pandas as pd
from scipy.stats import spearmanr, pointbiserialr

def information_coefficient(feature: pd.Series, target: pd.Series, kind: str) -> float:
    mask = feature.notna() & target.notna()
    f, y = feature[mask].to_numpy(), target[mask].to_numpy()
    if len(f) < 30:
        return float("nan")
    try:
        degenerate = np.nanstd(f.astype(float)) == 0
    except (TypeError, ValueError):
        # non-numeric (e.g. string-labeled categorical) feature: fall back
        # to a uniqueness check for degeneracy instead of crashing.
        degenerate = pd.Series(f).nunique(dropna=True) < 2
    if degenerate:
        return float("nan")
    if kind == "continuous":
        return float(spearmanr(f, y)[0])          # [0]=coefficient; version-robust
    if kind == "binary":
        if set(np.unique(f)) - {0, 1}:
            f = (f > np.median(f)).astype(int)
        if len(np.unique(f)) < 2:
            return float("nan")
        return float(pointbiserialr(f, y)[0])
    if kind == "categorical":
        # correlation ratio (eta): between-group variance / total variance
        cats = pd.Series(f)
        overall = y.mean()
        ss_between = sum(len(y[cats == c]) * (y[cats == c].mean() - overall) ** 2
                         for c in cats.unique())
        ss_total = ((y - overall) ** 2).sum()
        return float(np.sqrt(ss_between / ss_total)) if ss_total > 0 else float("nan")
    raise ValueError(f"unknown kind {kind!r}")
