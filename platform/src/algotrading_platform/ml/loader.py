"""Weights loader with local cache and SHA256 verification.

Weights are addressed by S3 URI and cached at ``~/.algoplat/weights/<sha256>.bin``
so we never re-download the same file. The hash is computed once on first
download and stored alongside the cache entry.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from algotrading_platform.persistence.s3 import S3Client, sha256_file

log = logging.getLogger(__name__)


def cache_root() -> Path:
    home = Path(os.environ.get("ALGOPLAT_HOME", Path.home() / ".algoplat"))
    p = home / "weights"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass(frozen=True)
class LoadedWeights:
    local_path: Path
    sha256: str
    uri: str


def _index_path() -> Path:
    return cache_root() / "_index.json"


def _read_index() -> dict[str, dict]:
    p = _index_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def _write_index(idx: dict[str, dict]) -> None:
    _index_path().write_text(json.dumps(idx, indent=2))


def load_weights(uri: str, *, s3: S3Client | None = None, expected_sha256: str | None = None) -> LoadedWeights:
    """Download (or hit local cache) weights for ``uri`` and return its local path + sha256.

    Args:
        uri: ``s3://bucket/key`` or local file path (``file:///...`` or plain path).
        s3: optional pre-configured client; one is created if not provided.
        expected_sha256: if given, verify the downloaded file matches.
    """
    if uri.startswith("/") or uri.startswith("file://"):
        local = Path(uri.removeprefix("file://"))
        sha = sha256_file(local)
        if expected_sha256 and sha != expected_sha256:
            raise ValueError(f"sha256 mismatch for {uri}: got {sha}, expected {expected_sha256}")
        return LoadedWeights(local_path=local, sha256=sha, uri=uri)

    idx = _read_index()
    if uri in idx:
        entry = idx[uri]
        cached = Path(entry["path"])
        if cached.exists():
            return LoadedWeights(local_path=cached, sha256=entry["sha256"], uri=uri)

    s3 = s3 or S3Client()
    tmp = cache_root() / f".{hashlib.md5(uri.encode()).hexdigest()}.tmp"
    log.info("downloading weights %s", uri)
    s3.download_file(uri, tmp)
    sha = sha256_file(tmp)
    if expected_sha256 and sha != expected_sha256:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"sha256 mismatch for {uri}: got {sha}, expected {expected_sha256}")
    final = cache_root() / f"{sha}.bin"
    tmp.replace(final)
    idx[uri] = {"path": str(final), "sha256": sha}
    _write_index(idx)
    return LoadedWeights(local_path=final, sha256=sha, uri=uri)
