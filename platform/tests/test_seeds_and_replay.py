from __future__ import annotations

import uuid

import numpy as np

from algotrading_platform.ml.seeds import seed_everything, stable_seed_for


def test_stable_seed_deterministic():
    s1 = stable_seed_for("run", uuid.UUID("12345678-1234-5678-1234-567812345678"))
    s2 = stable_seed_for("run", uuid.UUID("12345678-1234-5678-1234-567812345678"))
    assert s1 == s2
    assert 0 <= s1 < 2**31 - 1


def test_seed_everything_makes_numpy_deterministic():
    seed_everything(42)
    a = np.random.rand(5)
    seed_everything(42)
    b = np.random.rand(5)
    np.testing.assert_array_equal(a, b)
