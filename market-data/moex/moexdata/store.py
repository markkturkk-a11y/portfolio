"""Lake writes: one Parquet file per completed task, written atomically (tmp + rename).

Re-running a task overwrites its file, so collection is idempotent and resumable. Each file carries key-value
metadata: dataset, task key, source endpoint, fetched_at (UTC), rows. Hive-style directories (`key=value`) let
DuckDB / polars read partitions as columns.
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .config import Paths

COMPRESSION = "zstd"
COMPRESSION_LEVEL = 6


def safe(part: str) -> str:
    """A path component: keep secids like 'RU000A0JX0J2' or 'SiZ6'; escape characters Windows forbids."""
    bad = '<>:"/\\|?*'
    return "".join("_" if ch in bad else ch for ch in str(part)).strip() or "_"


def lake_file(p: Paths, dataset: str, *parts: str, name: str) -> Path:
    return p.lake.joinpath(safe(dataset), *[safe(x) for x in parts], safe(name) + ".parquet")


def write_parquet(path: Path, table: pa.Table, meta: dict | None = None, skip_empty: bool = False) -> int:
    """Atomically write `table` to `path`. Returns the row count. A column-less table writes nothing. With
    skip_empty=True a table without rows writes nothing either and removes a stale file at `path` (the lake
    convention 'no empty files'); without it an empty table with columns is written (schema-only file)."""
    if table.num_columns == 0 or (skip_empty and table.num_rows == 0):
        if skip_empty and path.exists():
            path.unlink()
        return 0
    md = dict(table.schema.metadata or {})
    info = {"fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "rows": table.num_rows,
            **(meta or {})}
    md[b"moexdata"] = json.dumps(info, ensure_ascii=False, default=str).encode()
    table = table.replace_schema_metadata(md)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    try:
        with open(tmp, 'wb') as f:
            pq.write_table(table, f, compression=COMPRESSION, compression_level=COMPRESSION_LEVEL)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    return table.num_rows


def write_raw_json(p: Paths, source: str, rel: str, doc) -> Path:
    """Keep a raw JSON payload (reference snapshots etc.) gzipped under raw/<source>/<rel>.json.gz."""
    path = p.raw / safe(source) / (rel + ".json.gz")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    try:
        with open(tmp, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb") as gz:
                gz.write(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    return path


def read_meta(path: Path) -> dict:
    md = pq.read_schema(path).metadata or {}
    raw = md.get(b"moexdata")
    return json.loads(raw) if raw else {}
