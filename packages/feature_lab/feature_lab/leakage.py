from __future__ import annotations
from dataclasses import dataclass
import numpy as np, pandas as pd

@dataclass
class LeakageResult:
    passed: bool
    n_checked: int
    n_mismatch: int
    first_mismatch: dict | None

def _equal(a: float, b: float, tol: float) -> bool:
    if pd.isna(a) and pd.isna(b):
        return True
    if pd.isna(a) or pd.isna(b):
        return False
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return a == b

def _safe_val(x):
    if pd.isna(x):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return x

def leakage_check(compute, df: pd.DataFrame, warmup: int, n_samples: int,
                  seed: int, tol: float = 1e-9) -> LeakageResult:
    full = compute(df)
    rng = np.random.default_rng(seed)
    n = len(df)
    lo = max(warmup, 1)
    positions = np.arange(lo, n)
    if len(positions) > n_samples:
        positions = np.sort(rng.choice(positions, size=n_samples, replace=False))
    if len(positions) == 0:
        return LeakageResult(
            passed=False,
            n_checked=0,
            n_mismatch=0,
            first_mismatch={"reason": "no positions checked (warmup >= len(df))"},
        )
    n_mismatch = 0
    first = None
    for t in positions:
        online = compute(df.iloc[: t + 1]).iloc[-1]
        if not _equal(full.iloc[t], online, tol):
            n_mismatch += 1
            if first is None:
                first = {"pos": int(t), "full": _safe_val(full.iloc[t]), "online": _safe_val(online)}
    return LeakageResult(n_mismatch == 0, len(positions), n_mismatch, first)
