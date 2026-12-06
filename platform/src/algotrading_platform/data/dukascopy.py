"""Dukascopy tick fetcher.

Uses the ``dukascopy-python`` package to pull tick data, then groups it by month
and persists to a Parquet directory (one file per month) for efficient access by
ParquetDataCatalog and DuckDB.

We don't write directly into Nautilus' ParquetDataCatalog here — see
``catalog.py`` for the ingestion step (raw parquet -> Nautilus types).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

log = logging.getLogger(__name__)

# Per-week fetch timeout. We fetch in weekly chunks; one week of EUR/USD ticks
# should arrive in <60s on a normal link, so 90s is a generous watchdog.
DEFAULT_FETCH_TIMEOUT_S = 90
DEFAULT_RETRIES = 3
RETRY_BACKOFF_S = 5


def _run_with_timeout(fn: Callable[..., Any], timeout_s: float) -> Any:
    """Run ``fn()`` in a worker thread; raise FuturesTimeoutError if it doesn't finish in time.

    Note: we cannot truly kill the worker thread on timeout (Python limitation),
    but the daemon executor will be GC'd and the network socket will eventually
    be closed by the OS. The point is to unblock the caller.
    """
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="duka-fetch") as ex:
        fut = ex.submit(fn)
        return fut.result(timeout=timeout_s)


def _fetch_with_retry(
    fetch_fn: Callable[..., Any],
    *,
    label: str,
    timeout_s: float,
    retries: int,
):
    """Call ``fetch_fn()``. On timeout/exception, retry up to ``retries`` times with backoff."""
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return _run_with_timeout(fetch_fn, timeout_s)
        except FuturesTimeoutError:
            last_err = TimeoutError(f"{label} timed out after {timeout_s}s")
            log.warning("%s: timeout (attempt %d/%d), backing off %ds", label, attempt, retries, RETRY_BACKOFF_S)
        except Exception as e:
            last_err = e
            log.warning("%s: %s: %s (attempt %d/%d), backing off %ds",
                        label, type(e).__name__, e, attempt, retries, RETRY_BACKOFF_S)
        if attempt < retries:
            time.sleep(RETRY_BACKOFF_S * attempt)  # linear backoff
    raise last_err if last_err else RuntimeError(f"{label} failed without exception")


@dataclass(frozen=True)
class FetchSpec:
    symbol: str       # 'EURUSD'
    start: date
    end: date         # inclusive
    out_dir: Path     # raw_dir / symbol / 'ticks'


def _instrument_for(symbol: str):
    """Resolve ``EURUSD`` -> dukascopy_python.instruments.INSTRUMENT_FX_MAJORS_EUR_USD."""
    import dukascopy_python.instruments as inst

    sym = symbol.upper()
    candidates = [
        f"INSTRUMENT_FX_MAJORS_{sym[:3]}_{sym[3:]}",
        f"INSTRUMENT_FX_CROSSES_{sym[:3]}_{sym[3:]}",
        f"INSTRUMENT_FX_METALS_{sym[:3]}_{sym[3:]}",
    ]
    for name in candidates:
        if hasattr(inst, name):
            return getattr(inst, name)
    raise ValueError(f"unknown FX symbol for dukascopy: {symbol}")


def _month_ranges(start: date, end: date) -> Iterator[tuple[datetime, datetime]]:
    cur = datetime(start.year, start.month, 1, tzinfo=UTC)
    end_dt = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=UTC)
    while cur <= end_dt:
        if cur.month == 12:
            nxt = cur.replace(year=cur.year + 1, month=1)
        else:
            nxt = cur.replace(month=cur.month + 1)
        yield cur, min(nxt - timedelta(seconds=1), end_dt)
        cur = nxt


def _week_ranges_in_month(m_start: datetime, m_end: datetime) -> Iterator[tuple[datetime, datetime]]:
    """Split a month into weekly chunks. Last chunk is clamped to ``m_end``."""
    cur = m_start
    while cur <= m_end:
        nxt = cur + timedelta(days=7)
        end = min(nxt - timedelta(seconds=1), m_end)
        yield cur, end
        cur = nxt


def _chunk_path(out_dir: Path, m_start: datetime, w_start: datetime) -> Path:
    """Path for a per-week chunk inside the month directory."""
    chunk_dir = out_dir / "_chunks" / f"{m_start:%Y-%m}"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    return chunk_dir / f"{w_start:%Y-%m-%d}.parquet"


def _consolidate_month(
    out_dir: Path,
    m_start: datetime,
    fname: Path,
    expected_chunks: int,
) -> bool:
    """If all weekly chunks for this month exist, merge them into ``fname`` and clean up.

    Returns True iff the month file was produced (or already existed).
    """
    if fname.exists():
        return True
    chunk_dir = out_dir / "_chunks" / f"{m_start:%Y-%m}"
    if not chunk_dir.exists():
        return False
    chunks = sorted(chunk_dir.glob("*.parquet"))
    if len(chunks) < expected_chunks:
        # not all weeks fetched yet — leave chunks for next run
        return False
    frames = [pd.read_parquet(c) for c in chunks]
    if not frames:
        return False
    merged = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["ts"]).sort_values("ts")
    tmp = fname.with_suffix(".parquet.tmp")
    merged.to_parquet(tmp, compression="snappy", index=False)
    tmp.replace(fname)
    log.info("consolidated %s from %d weekly chunks (%d rows)", fname.name, len(chunks), len(merged))
    # clean up chunk dir
    for c in chunks:
        c.unlink(missing_ok=True)
    try:
        chunk_dir.rmdir()
    except OSError:
        pass
    return True


def _fetch_weekly(
    *,
    spec_symbol: str,
    out_dir: Path,
    start: date,
    end: date,
    fetch_call: Callable[[datetime, datetime], Any],
    label_prefix: str,
    timeout_s: float,
    retries: int,
    skip_failed: bool,
    inter_chunk_sleep_s: float = 1.0,
) -> list[Path]:
    """Common driver: per-month -> per-week chunks -> consolidate.

    For each month in [start, end]:
      - if month .parquet already exists: skip
      - else, for each weekly slice: if chunk exists skip; else fetch + save chunk
      - after all weeks of the month are present: merge into month .parquet, clear chunks
      - on failure of a week: log and continue (or raise if not skip_failed)
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    for m_start, m_end in _month_ranges(start, end):
        fname = out_dir / f"{m_start:%Y-%m}.parquet"
        if fname.exists():
            log.info("skip %s (exists)", fname.name)
            written.append(fname)
            continue

        weeks = list(_week_ranges_in_month(m_start, m_end))
        log.info("=== %s %s %s..%s (%d weekly chunks) ===",
                 label_prefix, spec_symbol, m_start.date(), m_end.date(), len(weeks))

        for w_start, w_end in weeks:
            chunk_path = _chunk_path(out_dir, m_start, w_start)
            if chunk_path.exists():
                log.info("  skip chunk %s (exists)", chunk_path.name)
                continue

            log.info("  fetch chunk %s..%s", w_start.date(), w_end.date())

            def _do(s=w_start, e=w_end):
                return fetch_call(s, e)

            try:
                df = _fetch_with_retry(
                    _do,
                    label=f"{label_prefix} {spec_symbol} {w_start:%Y-%m-%d}",
                    timeout_s=timeout_s,
                    retries=retries,
                )
            except Exception as e:
                log.error("  chunk %s..%s: giving up (%s: %s)",
                          w_start.date(), w_end.date(), type(e).__name__, e)
                if skip_failed:
                    continue
                raise

            if df is None or df.empty:
                # write an empty marker so we don't refetch dead weeks (e.g. holidays)
                empty_df = pd.DataFrame(columns=["ts"])
                empty_df.to_parquet(chunk_path, compression="snappy", index=False)
                log.info("  empty chunk %s..%s", w_start.date(), w_end.date())
                continue

            df = df.rename_axis("ts").reset_index()
            df["symbol"] = spec_symbol.upper()
            tmp = chunk_path.with_suffix(".parquet.tmp")
            df.to_parquet(tmp, compression="snappy", index=False)
            tmp.replace(chunk_path)
            log.info("  saved chunk %s (%d rows)", chunk_path.name, len(df))

            time.sleep(inter_chunk_sleep_s)

        if _consolidate_month(out_dir, m_start, fname, expected_chunks=len(weeks)):
            written.append(fname)
        else:
            log.warning("  month %s incomplete; chunks remain for next run", m_start.strftime("%Y-%m"))

    return written


def fetch_ticks(
    spec: FetchSpec,
    *,
    timeout_s: float = DEFAULT_FETCH_TIMEOUT_S,
    retries: int = DEFAULT_RETRIES,
    skip_failed: bool = True,
) -> list[Path]:
    """Fetch tick data via weekly chunks, consolidating into monthly parquet files.

    Args:
        timeout_s: per-week timeout (kills hung socket reads).
        retries: number of attempts per week before giving up.
        skip_failed: if True, log and continue to the next week/month after retries exhausted;
            if False, re-raise.
    """
    import dukascopy_python
    from dukascopy_python import TIME_UNIT_TICK

    instrument = _instrument_for(spec.symbol)

    def _call(s: datetime, e: datetime):
        return dukascopy_python.fetch(
            instrument,
            interval=TIME_UNIT_TICK,
            offer_side=dukascopy_python.OFFER_SIDE_BID,
            start=s,
            end=e,
        )

    return _fetch_weekly(
        spec_symbol=spec.symbol,
        out_dir=spec.out_dir,
        start=spec.start,
        end=spec.end,
        fetch_call=_call,
        label_prefix="ticks",
        timeout_s=timeout_s,
        retries=retries,
        skip_failed=skip_failed,
    )


def list_existing(symbol: str, out_dir: Path) -> list[Path]:
    p = out_dir / symbol.upper() / "ticks"
    if not p.exists():
        return []
    return sorted(p.glob("*.parquet"))


@dataclass(frozen=True)
class M1FetchSpec:
    symbol: str
    start: date
    end: date
    out_dir: Path     # raw_dir / symbol / 'm1'


def fetch_m1_bars(
    spec: M1FetchSpec,
    *,
    timeout_s: float = DEFAULT_FETCH_TIMEOUT_S,
    retries: int = DEFAULT_RETRIES,
    skip_failed: bool = True,
) -> list[Path]:
    """Fetch M1 OHLC bars (BID) via weekly chunks, consolidating into monthly parquet files."""
    import dukascopy_python
    from dukascopy_python import INTERVAL_MIN_1, OFFER_SIDE_BID

    instrument = _instrument_for(spec.symbol)

    def _call(s: datetime, e: datetime):
        return dukascopy_python.fetch(
            instrument,
            interval=INTERVAL_MIN_1,
            offer_side=OFFER_SIDE_BID,
            start=s,
            end=e,
        )

    return _fetch_weekly(
        spec_symbol=spec.symbol,
        out_dir=spec.out_dir,
        start=spec.start,
        end=spec.end,
        fetch_call=_call,
        label_prefix="m1",
        timeout_s=timeout_s,
        retries=retries,
        skip_failed=skip_failed,
    )


def list_existing_kind(symbol: str, kind: str, out_dir: Path) -> list[Path]:
    """List existing parquet files for ``kind`` ('ticks' or 'm1')."""
    p = out_dir / symbol.upper() / kind
    if not p.exists():
        return []
    return sorted(p.glob("*.parquet"))
