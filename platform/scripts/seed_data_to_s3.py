"""One-shot seed: fetch historical Dukascopy data and push it to our data bucket.

Run this once to populate ``s3://algotrading-data/`` from scratch.
Subsequent updates are handled by ``cron_update_data.py`` running on the server.

Usage::

    python scripts/seed_data_to_s3.py \
        --symbols EURUSD,GBPUSD,USDJPY,AUDUSD,USDCAD,USDCHF,NZDUSD \
        --ticks-from 2023-04-01 --ticks-to 2025-04-01 \
        --m1-from   2022-04-01 --m1-to   2025-04-01

Env required: ALGOPLAT_DATA_S3_ROOT, ALGOPLAT_S3_ENDPOINT,
              AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from algotrading_platform.data.catalog import CatalogManager
from algotrading_platform.data.dukascopy import (
    FetchSpec,
    M1FetchSpec,
    fetch_m1_bars,
    fetch_ticks,
)
from algotrading_platform.data.install import (
    DEFAULT_SYMBOLS,
    _make_s3_from_env,
    data_bucket_root,
    write_manifest,
)


def _parse_date(s: str):
    return datetime.strptime(s, "%Y-%m-%d").date()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    p.add_argument("--ticks-from", required=True, type=_parse_date)
    p.add_argument("--ticks-to", required=True, type=_parse_date)
    p.add_argument("--m1-from", required=True, type=_parse_date)
    p.add_argument("--m1-to", required=True, type=_parse_date)
    p.add_argument("--skip-ticks", action="store_true")
    p.add_argument("--skip-m1", action="store_true")
    p.add_argument("--skip-upload", action="store_true", help="only fetch locally, don't push to S3")
    p.add_argument(
        "--per-month-timeout",
        type=float,
        default=300.0,
        help="kill a month's fetch if it stalls this many seconds (default 300)",
    )
    p.add_argument(
        "--retries",
        type=int,
        default=3,
        help="retries per month before giving up (default 3)",
    )
    p.add_argument(
        "--fail-fast",
        action="store_true",
        help="stop on the first failed month instead of skipping it",
    )
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("seed")

    if not args.skip_upload:
        # Validate env early — fail before any download
        data_bucket_root()
        if not os.environ.get("ALGOPLAT_S3_ENDPOINT"):
            log.error("ALGOPLAT_S3_ENDPOINT not set")
            return 2

    mgr = CatalogManager()
    s3 = _make_s3_from_env() if not args.skip_upload else None
    root = data_bucket_root() if not args.skip_upload else None
    symbols = [s.strip().upper() for s in args.symbols.split(",")]

    for sym in symbols:
        if not args.skip_ticks:
            log.info("=== %s ticks %s..%s ===", sym, args.ticks_from, args.ticks_to)
            spec = FetchSpec(
                symbol=sym, start=args.ticks_from, end=args.ticks_to,
                out_dir=mgr.raw_dir / sym / "ticks",
            )
            files = fetch_ticks(
                spec,
                timeout_s=args.per_month_timeout,
                retries=args.retries,
                skip_failed=not args.fail_fast,
            )
            log.info("ticks: %d files", len(files))
            if not args.skip_upload:
                _push(s3, files, root, sym, "ticks", log)

        if not args.skip_m1:
            log.info("=== %s m1 %s..%s ===", sym, args.m1_from, args.m1_to)
            spec_m1 = M1FetchSpec(
                symbol=sym, start=args.m1_from, end=args.m1_to,
                out_dir=mgr.raw_dir / sym / "m1",
            )
            files = fetch_m1_bars(
                spec_m1,
                timeout_s=args.per_month_timeout,
                retries=args.retries,
                skip_failed=not args.fail_fast,
            )
            log.info("m1: %d files", len(files))
            if not args.skip_upload:
                _push(s3, files, root, sym, "m1", log)

    if not args.skip_upload:
        log.info("writing manifest")
        write_manifest(s3, symbols=tuple(symbols), kinds=("ticks", "m1"))
        log.info("done.")
    return 0


def _push(s3, files: list[Path], root: str, symbol: str, kind: str, log) -> None:
    for f in files:
        target = f"{root}/{kind}/{symbol}/{f.name}"
        head = s3.head(target)
        if head is not None and head.get("ContentLength") == f.stat().st_size:
            log.info("skip s3 %s", target)
            continue
        log.info("upload %s -> %s (%.1f MB)", f.name, target, f.stat().st_size / 1e6)
        s3.upload_file(f, target, content_type="application/octet-stream")


if __name__ == "__main__":
    sys.exit(main())
