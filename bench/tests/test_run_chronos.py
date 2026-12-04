"""Regression checks for bench/run_chronos.py (needs the ALGOTRADING_NEW venv: torch + chronos; skipped elsewhere)."""
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("chronos")

from bench import run_chronos as rch  # noqa: E402


def test_gpu_limit_is_enforced_not_just_reported():
    rch.check_gpu_limit(rch.GPU_LIMIT_MB)            # at the limit: fine
    with pytest.raises(RuntimeError, match="exceeds"):
        rch.check_gpu_limit(rch.GPU_LIMIT_MB + 1)    # above: must raise, not warn


def test_context_uses_only_closes_up_to_t():
    close = list(range(1000))
    import numpy as np
    c = np.asarray(close, dtype=float)
    ctx = rch.context_at(c, 600)
    assert ctx[-1] == 600 and len(ctx) == rch.CTX
    assert ctx.max() == 600            # nothing after t enters the context
    assert len(rch.context_at(c, 10)) == 11
