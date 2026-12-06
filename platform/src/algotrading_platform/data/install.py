"""``algoplat data install`` — pull historical FX data from our S3 bucket.

Idempotent. Compares (key, size) and downloads only missing or stale files.
The current month is always re-downloaded because it's still being filled by
the cron updater on the Windows server.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from algotrading_platform.data.catalog import CatalogManager
from algotrading_platform.persistence.s3 import S3Client, S3Uri

log = logging.getLogger(__name__)


# Default coverage policy for `algoplat data install` with no explicit args.
DEFAULT_SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD")
# kinds we ship in the data bucket
DATA_KINDS = ("ticks", "m1")


@dataclass
class SyncStats:
    downloaded: int = 0
    skipped: int = 0
    bytes_downloaded: int = 0


def data_bucket_root() -> str:
    """`s3://<bucket>/<optional-prefix>` from env. Required for install/cron."""
    root = os.environ.get("ALGOPLAT_DATA_S3_ROOT")
    if not root:
        raise RuntimeError(
            "ALGOPLAT_DATA_S3_ROOT env var not set. "
            "Set it to s3://<bucket-name> (e.g. s3://algotrading-platform-data)."
        )
    return root.rstrip("/")


def install_data(
    *,
    symbols: tuple[str, ...] = DEFAULT_SYMBOLS,
    kinds: tuple[str, ...] = DATA_KINDS,
    s3: S3Client | None = None,
    on_progress=None,
) -> SyncStats:
    """Sync the local catalog from our S3 bucket. Skip files that already match in size.

    Args:
        symbols: which symbols to pull (default: 7 majors)
        kinds: 'ticks' and/or 'm1'
        s3: optional pre-configured client
        on_progress: callable(downloaded:int, skipped:int, total:int) for UI

    Returns:
        SyncStats
    """
    s3 = s3 or _make_s3_from_env()
    mgr = CatalogManager()
    root = data_bucket_root()
    stats = SyncStats()

    current_month = datetime.now(UTC).strftime("%Y-%m")
    plan: list[tuple[str, Path, int]] = []  # (uri, local_path, expected_size)

    # 1) Build plan
    for sym in symbols:
        for kind in kinds:
            prefix = f"{root}/{kind}/{sym.upper()}/"
            keys_meta = _list_with_size(s3, prefix)
            for uri, size in keys_meta:
                fname = uri.rsplit("/", 1)[-1]
                if not fname.endswith(".parquet"):
                    continue
                local = mgr.raw_dir / sym.upper() / kind / fname
                plan.append((uri, local, size))

    total = len(plan)
    log.info("install plan: %d files across %d symbols × %d kinds", total, len(symbols), len(kinds))

    # 2) Execute
    for uri, local, expected in plan:
        is_current = current_month in local.name
        if local.exists() and local.stat().st_size == expected and not is_current:
            stats.skipped += 1
        else:
            local.parent.mkdir(parents=True, exist_ok=True)
            log.info("download %s -> %s (%d bytes)", uri, local, expected)
            s3.download_file(uri, local)
            stats.downloaded += 1
            stats.bytes_downloaded += expected
        if on_progress:
            on_progress(stats.downloaded, stats.skipped, total)

    log.info("install done: downloaded=%d skipped=%d (%.1f MB)",
             stats.downloaded, stats.skipped, stats.bytes_downloaded / 1e6)
    return stats


def write_manifest(s3: S3Client, *, symbols: tuple[str, ...], kinds: tuple[str, ...]) -> str:
    """Cron uploads a manifest after each update so clients can sanity-check coverage."""
    root = data_bucket_root()
    manifest = {
        "version": 1,
        "updated_at": datetime.now(UTC).isoformat(),
        "symbols": list(symbols),
        "kinds": list(kinds),
        "files": [],
    }
    for sym in symbols:
        for kind in kinds:
            prefix = f"{root}/{kind}/{sym.upper()}/"
            for uri, size in _list_with_size(s3, prefix):
                manifest["files"].append({"uri": uri, "size": size})

    import io

    buf = io.BytesIO(json.dumps(manifest, indent=2).encode())
    target = f"{root}/_manifest.json"
    s3.upload_fileobj(buf, target, content_type="application/json")
    return target


def read_manifest(s3: S3Client) -> dict | None:
    root = data_bucket_root()
    uri = f"{root}/_manifest.json"
    head = s3.head(uri)
    if head is None:
        return None
    import tempfile

    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        s3.download_file(uri, Path(tmp.name))
        return json.loads(Path(tmp.name).read_text())


def _list_with_size(s3: S3Client, prefix_uri: str) -> list[tuple[str, int]]:
    """List S3 objects with their size. Boto's list_objects_v2 already returns Size."""
    u = S3Uri.parse(prefix_uri)
    paginator = s3._get().get_paginator("list_objects_v2")
    out: list[tuple[str, int]] = []
    for page in paginator.paginate(Bucket=u.bucket, Prefix=u.key):
        for obj in page.get("Contents", []) or []:
            out.append((f"s3://{u.bucket}/{obj['Key']}", int(obj["Size"])))
    return out


def _make_s3_from_env() -> S3Client:
    """Build S3 client from our standard env vars. Supports any S3-compatible provider.

    Accepts both ``AWS_ACCESS_KEY_ID`` (boto3-native) and the shorter ``AWS_ACCESS_KEY``
    naming that some Russian S3 providers use in their docs. Same for the secret.
    boto3 only reads the *_ID / *_ACCESS_KEY forms, so we backfill them here.
    """
    if "AWS_ACCESS_KEY_ID" not in os.environ and "AWS_ACCESS_KEY" in os.environ:
        os.environ["AWS_ACCESS_KEY_ID"] = os.environ["AWS_ACCESS_KEY"]
    if "AWS_SECRET_ACCESS_KEY" not in os.environ and "AWS_SECRET_KEY" in os.environ:
        os.environ["AWS_SECRET_ACCESS_KEY"] = os.environ["AWS_SECRET_KEY"]

    return S3Client(
        endpoint_url=os.environ.get("ALGOPLAT_S3_ENDPOINT"),
        region=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION"),
    )
