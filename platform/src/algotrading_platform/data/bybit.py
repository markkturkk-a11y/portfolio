"""Bybit historical kline (OHLCV) fetcher for backtesting.

Nautilus' native Bybit adapter is live-only — it does not provide historical
bars for backtests. This module mirrors ``dukascopy.py``: it pulls candles and
writes flat monthly parquet files under ``raw/<SYMBOL>/klines_<interval>/``. The
catalog step (``catalog.py``) then wrangles those into Nautilus ``Bar`` objects.

Two sources, primary + fallback:

* **Public archives** (preferred for long ranges): Bybit publishes historical
  CSV archives with no rate limits. Hook: :func:`fetch_klines_archive`
  (stub — wire when archive coverage/format is finalized for the target symbols).
* **REST ``/v5/market/kline``** (active default): up to 1000 candles/request,
  rate-limited. Good for recent ranges and the days the daily archives lag
  behind. Implemented here as :func:`fetch_klines_rest`.

Raw parquet schema (one row per candle):
    ts (UTC datetime), open, high, low, close, volume, symbol
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

BYBIT_REST_BASE = {
    "mainnet": "https://api.bybit.com",
    "demo": "https://api.bybit.com",        # demo uses mainnet market data
    "testnet": "https://api-testnet.bybit.com",
}

# our timeframe code -> Bybit interval string
INTERVAL_MAP = {
    "M1": "1", "M3": "3", "M5": "5", "M15": "15", "M30": "30",
    "H1": "60", "H2": "120", "H4": "240", "H6": "360", "H12": "720",
    "D1": "D", "W1": "W",
}

MAX_LIMIT = 1000
RETRY_BACKOFF_S = 2
DEFAULT_RETRIES = 3


@dataclass(frozen=True)
class KlineFetchSpec:
    symbol: str            # 'BTCUSDT'
    interval: str          # our code, e.g. 'M5'
    start: date
    end: date              # inclusive
    out_dir: Path          # raw_dir / SYMBOL / 'klines_<interval>'
    category: str = "linear"   # spot | linear | inverse
    environment: str = "demo"  # selects REST base host


def _bybit_interval(interval: str) -> str:
    iv = INTERVAL_MAP.get(interval.upper())
    if iv is None:
        raise ValueError(f"unsupported interval {interval!r}; known: {sorted(INTERVAL_MAP)}")
    return iv


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _interval_seconds(interval: str) -> int:
    """Seconds per candle for the given timeframe code (for paging the window)."""
    table = {
        "M1": 60, "M3": 180, "M5": 300, "M15": 900, "M30": 1800,
        "H1": 3600, "H2": 7200, "H4": 14400, "H6": 21600, "H12": 43200,
        "D1": 86400, "W1": 604800,
    }
    return table[interval.upper()]


def _month_files(out_dir: Path, df: pd.DataFrame) -> list[Path]:
    """Split a candle DataFrame into monthly parquet files; idempotent per month."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    if df.empty:
        return written
    df = df.copy()
    df["_month"] = df["ts"].dt.strftime("%Y-%m")
    for month, group in df.groupby("_month"):
        fname = out_dir / f"{month}.parquet"
        group = group.drop(columns="_month").sort_values("ts").drop_duplicates(subset=["ts"])
        # merge with any existing month file
        if fname.exists():
            prev = pd.read_parquet(fname)
            group = (
                pd.concat([prev, group], ignore_index=True)
                .drop_duplicates(subset=["ts"])
                .sort_values("ts")
            )
        tmp = fname.with_suffix(".parquet.tmp")
        group.to_parquet(tmp, compression="snappy", index=False)
        tmp.replace(fname)
        written.append(fname)
        log.info("wrote %s (%d candles)", fname.name, len(group))
    return written


def _latest_ts_on_disk(out_dir: Path, start_ms: int, end_ms: int):
    """Return the latest candle timestamp (ms) already stored on disk within
    [start_ms, end_ms], or None if nothing is there.

    Used to skip re-downloading data we already have. We only trust a *contiguous
    forward* tail: callers resume from this point. Note this does NOT detect
    interior gaps — see ``fetch_klines_rest(force=...)`` to force a full refetch.
    """
    if not out_dir.exists():
        return None
    latest: int | None = None
    for f in sorted(out_dir.glob("*.parquet")):
        try:
            df = pd.read_parquet(f, columns=["ts"])
        except Exception:
            continue
        if df.empty:
            continue
        ts = pd.to_datetime(df["ts"], utc=True)
        in_range = ts[(ts.astype("int64") // 10**6 >= start_ms) & (ts.astype("int64") // 10**6 <= end_ms)]
        if in_range.empty:
            continue
        f_latest = int(in_range.max().value // 10**6)  # ns → ms
        latest = f_latest if latest is None else max(latest, f_latest)
    return latest


def _default_http_get(url: str, params: dict) -> dict:
    import httpx

    with httpx.Client(timeout=30) as c:
        r = c.get(url, params=params)
        r.raise_for_status()
        return r.json()


def fetch_klines_rest(
    spec: KlineFetchSpec,
    *,
    http_get: Callable[[str, dict], dict] | None = None,
    retries: int = DEFAULT_RETRIES,
    inter_page_sleep_s: float = 0.2,
    force: bool = False,
) -> list[Path]:
    """Fetch candles via Bybit REST, paging backward 1000 at a time.

    Incremental by default: if data for part of the range is already on disk,
    only the missing forward tail is downloaded (e.g. you have up to the 15th →
    only the 16th onward is fetched). The latest stored candle is re-fetched so a
    previously unfinalized candle gets refreshed. Pass ``force=True`` to ignore
    on-disk data and refetch the whole range (use this if there might be interior
    gaps — the incremental path only tracks a contiguous forward tail).

    ``http_get(url, params) -> json_dict`` is injectable for tests. Returns the
    list of monthly parquet files written/updated.
    """
    http_get = http_get or _default_http_get
    base = BYBIT_REST_BASE.get(spec.environment, BYBIT_REST_BASE["mainnet"])
    url = f"{base}/v5/market/kline"
    bybit_iv = _bybit_interval(spec.interval)
    step = _interval_seconds(spec.interval)

    start_dt = datetime(spec.start.year, spec.start.month, spec.start.day, tzinfo=UTC)
    end_dt = datetime(spec.end.year, spec.end.month, spec.end.day, 23, 59, 59, tzinfo=UTC)
    start_ms, end_ms = _ms(start_dt), _ms(end_dt)

    # Incremental: resume from the latest candle already on disk (re-fetch it to
    # refresh a possibly-unfinalized last candle). Skips everything before it.
    if not force:
        latest = _latest_ts_on_disk(spec.out_dir, start_ms, end_ms)
        if latest is not None:
            # Covered if no further candle could have opened before end_ms: the
            # last candle that can start within the range opens at end_ms - step.
            step_ms = step * 1000
            if latest >= end_ms - step_ms:
                log.info(
                    "%s %s: range fully covered on disk up to %s — skipping fetch",
                    spec.symbol, spec.interval,
                    datetime.fromtimestamp(latest / 1000, tz=UTC).isoformat(),
                )
                return sorted(spec.out_dir.glob("*.parquet"))
            resume_ms = latest  # inclusive: refetch last (maybe-unfinalized) candle
            log.info(
                "%s %s: resuming from %s (had data up to it; fetching tail only)",
                spec.symbol, spec.interval,
                datetime.fromtimestamp(resume_ms / 1000, tz=UTC).isoformat(),
            )
            start_ms = max(start_ms, resume_ms)

    rows: list[dict] = []
    cursor_end = end_ms
    while cursor_end > start_ms:
        # window covering up to MAX_LIMIT candles ending at cursor_end
        window_start = max(start_ms, cursor_end - MAX_LIMIT * step * 1000)
        params = {
            "category": spec.category,
            "symbol": spec.symbol.upper(),
            "interval": bybit_iv,
            "start": window_start,
            "end": cursor_end,
            "limit": MAX_LIMIT,
        }
        payload = _get_with_retry(http_get, url, params, retries=retries,
                                  label=f"{spec.symbol} {spec.interval} <= {cursor_end}")
        candles = (payload.get("result") or {}).get("list") or []
        if not candles:
            break
        # Bybit returns DESCENDING by startTime
        for c in candles:
            ts_ms = int(c[0])
            if ts_ms < start_ms:
                continue
            rows.append(
                {
                    "ts": datetime.fromtimestamp(ts_ms / 1000, tz=UTC),
                    "open": float(c[1]),
                    "high": float(c[2]),
                    "low": float(c[3]),
                    "close": float(c[4]),
                    "volume": float(c[5]),
                    "symbol": spec.symbol.upper(),
                }
            )
        oldest_ms = int(candles[-1][0])
        if oldest_ms <= window_start:
            cursor_end = oldest_ms - step * 1000  # page further back
        else:
            cursor_end = oldest_ms - step * 1000
        if oldest_ms <= start_ms:
            break
        time.sleep(inter_page_sleep_s)

    df = pd.DataFrame(rows)
    return _month_files(spec.out_dir, df)


def _get_with_retry(http_get, url, params, *, retries: int, label: str) -> dict:
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            payload = http_get(url, params)
            ret_code = payload.get("retCode")
            if ret_code not in (None, 0):
                raise RuntimeError(f"bybit retCode={ret_code}: {payload.get('retMsg')}")
            return payload
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("%s: %s (attempt %d/%d)", label, e, attempt, retries)
            if attempt < retries:
                time.sleep(RETRY_BACKOFF_S * attempt)
    raise last if last else RuntimeError(f"{label} failed")


def fetch_klines_archive(spec: KlineFetchSpec) -> list[Path]:  # pragma: no cover - stub
    """Preferred long-range source: Bybit public historical CSV archives.

    Not yet wired. Bybit publishes per-day archives at
    https://public.bybit.com/ ; the exact directory layout differs by product
    and has changed over time, so we leave this as the documented extension
    point and default to :func:`fetch_klines_rest` for now.
    """
    raise NotImplementedError(
        "Bybit public-archive ingest not wired yet; use fetch_klines_rest()"
    )


def fetch_klines(spec: KlineFetchSpec, **kwargs) -> list[Path]:
    """Fetch candles, preferring archives, falling back to REST.

    Currently the archive path is a stub, so this always uses REST. The seam is
    here so the long-range archive source can be slotted in without touching
    callers.
    """
    try:
        return fetch_klines_archive(spec)
    except NotImplementedError:
        return fetch_klines_rest(spec, **kwargs)
