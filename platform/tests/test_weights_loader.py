from __future__ import annotations

from pathlib import Path

import pytest

from algotrading_platform.ml.loader import load_weights
from algotrading_platform.persistence.s3 import sha256_file


def test_load_local_file(tmp_path: Path):
    f = tmp_path / "w.bin"
    f.write_bytes(b"hello-weights")
    out = load_weights(str(f))
    assert out.local_path == f
    assert out.sha256 == sha256_file(f)


def test_sha256_mismatch_raises(tmp_path: Path):
    f = tmp_path / "w.bin"
    f.write_bytes(b"hello-weights")
    with pytest.raises(ValueError):
        load_weights(str(f), expected_sha256="0" * 64)
