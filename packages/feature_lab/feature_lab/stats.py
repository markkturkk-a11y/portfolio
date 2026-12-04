from __future__ import annotations
import numpy as np, pandas as pd
from .ic import information_coefficient

def _block_shuffle(y: np.ndarray, block: int, rng) -> np.ndarray:
    n = len(y)
    n_blocks = int(np.ceil(n / block))
    blocks = [y[i * block:(i + 1) * block] for i in range(n_blocks)]
    order = rng.permutation(n_blocks)
    return np.concatenate([blocks[i] for i in order])[:n]

def block_permutation_pvalue(feature: pd.Series, target: pd.Series, kind: str,
                             block: int, n_perm: int, seed: int) -> float:
    if n_perm <= 0:
        return float("nan")
    mask = feature.notna() & target.notna()
    f, y = feature[mask].to_numpy(), target[mask].to_numpy()
    obs = abs(information_coefficient(pd.Series(f), pd.Series(y), kind))
    if np.isnan(obs):
        return float("nan")
    rng = np.random.default_rng(seed)
    ge = 0
    for _ in range(n_perm):
        ys = _block_shuffle(y, block, rng)
        perm = abs(information_coefficient(pd.Series(f), pd.Series(ys), kind))
        if not np.isnan(perm) and perm >= obs:
            ge += 1
    return (ge + 1) / (n_perm + 1)

def benjamini_hochberg(pvalues: list[float], alpha: float) -> list[bool]:
    out = [False] * len(pvalues)
    valid = [(i, p) for i, p in enumerate(pvalues) if not np.isnan(p)]
    if not valid:
        return out
    valid.sort(key=lambda t: t[1])
    m = len(valid)
    max_rank = 0
    for rank, (_, p) in enumerate(valid, start=1):
        if p <= alpha * rank / m:
            max_rank = rank
    for rank, (i, _) in enumerate(valid, start=1):
        if rank <= max_rank:
            out[i] = True
    return out
