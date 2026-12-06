"""Cron job: keep the S3 data bucket fresh.

Designed to run on the Windows live-trading server (or any machine with internet
+ S3 creds). Once a day:
  1. Compute the rolling window we want covered (last N days for ticks,
     last M months for M1).
  2. For each symbol & kind, refetch the current month and the previous month
     (Dukascopy publishes data with a small lag; rewriting the prev month is
     cheap and ensures we don't miss the month-end fill).
  3. Upload only files whose local size differs from S3.
  4. Refresh the manifest.

Suggested schedule (Windows Task Scheduler):
    Daily, 03:00 server local time, run:
        python C:\\algoplat\\scripts\\cron_update_data.py
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, date, datetime, timedelta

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


def _first_of_month(d: date) -> date:
    return d.replace(day=1)


def _prev_month(d: date) -> date:
    first = _first_of_month(d)
    last_prev = first - timedelta(days=1)
    return _first_of_month(last_prev)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    p.add_argument(
        "--ticks-window-days",
        type=int,
        default=60,
        help="how far back to refetch ticks. Older months stay frozen on S3.",
    )
    p.add_argument(
        "--m1-window-days",
        type=int,
        default=120,
        help="how far back to refetch M1 bars.",
    )
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("cron")

    today = datetime.now(UTC).date()
    ticks_start = _first_of_month(today - timedelta(days=args.ticks_window_days))
    m1_start = _first_of_month(today - timedelta(days=args.m1_window_days))
    log.info("window: ticks %s..%s, m1 %s..%s", ticks_start, today, m1_start, today)

    data_bucket_root()  # fail-fast on missing env
    if not os.environ.get("ALGOPLAT_S3_ENDPOINT"):
        log.error("ALGOPLAT_S3_ENDPOINT not set")
        return 2

    mgr = CatalogManager()
    s3 = _make_s3_from_env()
    root = data_bucket_root()

    # The current month is always re-pulled (it's still being filled).
    current_month_tag = f"{today:%Y-%m}"
    prev_month_tag = f"{_prev_month(today):%Y-%m}"

    for sym in [s.strip().upper() for s in args.symbols.split(",")]:
        # 1) Refetch the rolling tick window (months in [ticks_start..today])
        log.info("[%s] ticks rolling window", sym)
        ticks_dir = mgr.raw_dir / sym / "ticks"
        # Force re-pull of current+previous month by deleting them first
        for tag in (current_month_tag, prev_month_tag):
            stale = ticks_dir / f"{tag}.parquet"
            if stale.exists():
                stale.unlink()
        spec = FetchSpec(symbol=sym, start=ticks_start, end=today, out_dir=ticks_dir)
        files_t = fetch_ticks(spec, skip_failed=True)
        _upload_changed(s3, files_t, root, sym, "ticks", log)

        # 2) Same for M1
        log.info("[%s] m1 rolling window", sym)
        m1_dir = mgr.raw_dir / sym / "m1"
        for tag in (current_month_tag, prev_month_tag):
            stale = m1_dir / f"{tag}.parquet"
            if stale.exists():
                stale.unlink()
        spec_m1 = M1FetchSpec(symbol=sym, start=m1_start, end=today, out_dir=m1_dir)
        files_m = fetch_m1_bars(spec_m1, skip_failed=True)
        _upload_changed(s3, files_m, root, sym, "m1", log)

    # 3) Refresh manifest
    log.info("refreshing manifest")
    write_manifest(s3, symbols=tuple(s.strip().upper() for s in args.symbols.split(",")),
                   kinds=("ticks", "m1"))
    log.info("done.")
    return 0


def _upload_changed(s3, files, root: str, symbol: str, kind: str, log) -> None:
    for f in files:
        target = f"{root}/{kind}/{symbol}/{f.name}"
        head = s3.head(target)
        if head is not None and head.get("ContentLength") == f.stat().st_size:
            continue  # bit-identical, skip
        log.info("upload %s -> %s (%.1f MB)", f.name, target, f.stat().st_size / 1e6)
        s3.upload_file(f, target, content_type="application/octet-stream")


if __name__ == "__main__":
    sys.exit(main())
