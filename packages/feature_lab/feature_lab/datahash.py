# feature_lab/feature_lab/datahash.py
"""Content hashes for the local ``data/`` tree — one per source (``tf/symbol``).

Why this exists: ``data/`` is gitignored, so nothing in the repo proves that a
teammate's local data matches what produced earlier results. This module
computes a stable content hash per source and pins them in a lock file
(``feature_lab/data.lock.json``) so the user can assert their data is identical
before trusting a run. The lock file is local: it is not shipped with the
repository, and ``check`` reports "lock file not found" when it is absent.

The hash is over the *canonical* OHLCV content returned by ``load_ohlcv``
(sorted, de-duplicated, fixed columns), NOT the raw parquet bytes — so it is
invariant to compression, row-group layout, and how the data is split across
monthly files. Only the actual timestamps and OHLCV values move it. Timestamps
are normalised to int64 nanoseconds and prices/volume to float64 so the digest
is independent of the on-disk datetime resolution (µs vs ns) or float width.

Note: this sha256 is deliberately distinct from the ``sha1(close)`` in
``report.dataset_manifest`` that names ``runs/`` folders — different algorithm,
different columns, different purpose.

Usage::

    python -m feature_lab.datahash show     # print current per-source hashes
    python -m feature_lab.datahash write     # (re)generate the lock file
    python -m feature_lab.datahash check     # assert local data == lock (exit 1 on mismatch)
"""
from __future__ import annotations
import argparse, hashlib, json, sys
from pathlib import Path
import pandas as pd
from .data import DATA_DIR, load_ohlcv

LOCK_PATH = Path(__file__).resolve().parent.parent / "data.lock.json"
_HASH_COLS = ("open", "high", "low", "close", "volume")


def content_sha256(df: pd.DataFrame) -> str:
    """sha256 of the canonical OHLCV content, resolution-independent."""
    h = hashlib.sha256()
    ts_ns = df["ts"].dt.as_unit("ns").astype("int64").to_numpy()
    h.update(b"ts")
    h.update(ts_ns.tobytes())
    for col in _HASH_COLS:
        h.update(col.encode())
        h.update(df[col].astype("float64").to_numpy().tobytes())
    return h.hexdigest()


def discover_sources(data_dir: str | None = None) -> list[tuple[str, str]]:
    """All (tf, symbol) leaf dirs under data/ that contain parquet files."""
    root = Path(data_dir or DATA_DIR)
    out: list[tuple[str, str]] = []
    for tf_dir in sorted(p for p in root.glob("*") if p.is_dir()):
        for sym_dir in sorted(p for p in tf_dir.glob("*") if p.is_dir()):
            if any(sym_dir.glob("*.parquet")):
                out.append((tf_dir.name, sym_dir.name))
    return out


def hash_source(symbol: str, tf: str, data_dir: str | None = None) -> dict:
    df = load_ohlcv(symbol, tf, data_dir=data_dir)
    return {"rows": int(len(df)),
            "start": str(df["ts"].iloc[0]),
            "end": str(df["ts"].iloc[-1]),
            "sha256": content_sha256(df)}


def hash_all(data_dir: str | None = None) -> dict:
    """Map ``"tf/symbol" -> {rows, start, end, sha256}`` for every source."""
    return {f"{tf}/{sym}": hash_source(sym, tf, data_dir=data_dir)
            for tf, sym in discover_sources(data_dir)}


def write_lock(data_dir: str | None = None, lock_path: str | None = None) -> dict:
    manifest = hash_all(data_dir)
    Path(lock_path or LOCK_PATH).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def verify(data_dir: str | None = None,
           lock_path: str | None = None) -> tuple[bool, list[str]]:
    """Recompute hashes and compare to the lock. Returns (ok, human-readable diffs)."""
    lp = Path(lock_path or LOCK_PATH)
    if not lp.is_file():
        return False, [f"lock file not found: {lp} "
                       f"(run `python -m feature_lab.datahash write`)"]
    expected = json.loads(lp.read_text())
    actual = hash_all(data_dir)
    diffs: list[str] = []
    for key in sorted(set(expected) | set(actual)):
        e, a = expected.get(key), actual.get(key)
        if e is None:
            diffs.append(f"[extra ] {key}: present locally ({a['sha256'][:12]}), "
                         f"absent from lock")
        elif a is None:
            diffs.append(f"[missing] {key}: in lock ({e['sha256'][:12]}) "
                         f"but not found locally")
        elif e["sha256"] != a["sha256"]:
            diffs.append(f"[differ ] {key}: lock {e['sha256'][:12]} != "
                         f"local {a['sha256'][:12]} (rows {e['rows']}->{a['rows']})")
    return (not diffs), diffs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="datahash",
                                 description="per-source content hashes for data/")
    ap.add_argument("cmd", choices=["show", "write", "check"])
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--lock", default=None, help="lock file path (default data.lock.json)")
    a = ap.parse_args(argv)

    if a.cmd == "show":
        for key, v in hash_all(a.data_dir).items():
            print(f"{key:16s} {v['sha256'][:12]}  {v['rows']:>7d} bars  "
                  f"{v['start']} .. {v['end']}")
        return 0
    if a.cmd == "write":
        manifest = write_lock(a.data_dir, a.lock)
        print(f"wrote {a.lock or LOCK_PATH} ({len(manifest)} sources)")
        return 0
    # check
    ok, diffs = verify(a.data_dir, a.lock)
    if ok:
        print("OK — local data matches the lock")
        return 0
    print("MISMATCH — local data differs from the lock:")
    for d in diffs:
        print(f"  {d}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
