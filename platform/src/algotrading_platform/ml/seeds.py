"""Determinism utilities for ML inference.

We need a deterministic seed for every prediction so that an offline replay
(``algoplat ml-replay <prediction_id>``) lands on the same output.
"""

from __future__ import annotations

import hashlib
import os
import random
import uuid


def stable_seed_for(*parts: object, mod: int = 2**31 - 1) -> int:
    """Deterministic 31-bit seed from arbitrary parts (e.g. run_id, prediction_id)."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:4], "big") % mod


def seed_everything(seed: int) -> None:
    """Seed all common RNGs. Called by the runner before each predict() call."""
    random.seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)
    try:
        import numpy as np

        np.random.seed(seed)
    except Exception:
        pass
    try:
        import torch

        torch.manual_seed(seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
    except Exception:
        pass


def new_prediction_id() -> uuid.UUID:
    return uuid.uuid4()
