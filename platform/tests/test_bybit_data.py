"""Tests for the Bybit kline fetcher + crypto catalog ingest."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from algotrading_platform.data.bybit import (
    INTERVAL_MAP,
    KlineFetchSpec,
    _bybit_interval,
    fetch_klines_rest,
)


def _candle(ts_ms: int, base_price: float) -> list:
    # [startTime, open, high, low, close, volume, turnover] — strings, like Bybit
    o = base_price
    return [str(ts_ms), str(o), str(o + 1), str(o - 1), str(o + 0.5), "10.0", "100.0"]


class _FakeBybit:
    """Serves descending candles for one window, then empties (paging stop)."""

    def __init__(self, candles: list[list]):
        # candles ascending by ts; we return descending slices within [start,end]
        self.candles = sorted(candles, key=lambda c: int(c[0]))
        self.calls = 0

    def __call__(self, url: str, params: dict) -> dict:
        self.calls += 1
        start, end = int(params["start"]), int(params["end"])
        window = [c for c in self.candles if start <= int(c[0]) <= end]
        window = sorted(window, key=lambda c: int(c[0]), reverse=True)[: params["limit"]]
        return {"retCode": 0, "retMsg": "OK", "result": {"list": window}}


# ===== interval mapping =====================================================

def test_interval_map_known():
    assert _bybit_interval("M5") == "5"
    assert _bybit_interval("H1") == "60"
    assert _bybit_interval("D1") == "D"


def test_interval_map_unknown_raises():
    with pytest.raises(ValueError):
        _bybit_interval("M2")


def test_all_intervals_have_seconds():
    from algotrading_platform.data.bybit import _interval_seconds

    for code in INTERVAL_MAP:
        assert _interval_seconds(code) > 0


# ===== REST fetcher (no network) ============================================

def test_fetch_klines_rest_writes_monthly_parquet(tmp_path):
    # 3 daily candles in Jan 2026
    base_ms = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)
    day = 86400 * 1000
    candles = [_candle(base_ms + i * day, 100.0 + i) for i in range(3)]
    fake = _FakeBybit(candles)

    spec = KlineFetchSpec(
        symbol="BTCUSDT", interval="D1",
        start=date(2026, 1, 1), end=date(2026, 1, 3),
        out_dir=tmp_path / "klines",
    )
    written = fetch_klines_rest(spec, http_get=fake, inter_page_sleep_s=0)
    assert len(written) == 1
    assert written[0].name == "2026-01.parquet"

    df = pd.read_parquet(written[0])
    assert list(df.columns) == ["ts", "open", "high", "low", "close", "volume", "symbol"]
    assert len(df) == 3
    assert (df["symbol"] == "BTCUSDT").all()
    # ascending by ts after write
    assert df["ts"].is_monotonic_increasing


class _TrackingBybit(_FakeBybit):
    """Records the earliest 'start' window ever requested, to assert incremental
    behavior (we should never ask for candles older than what we already have)."""

    def __init__(self, candles):
        super().__init__(candles)
        self.min_start_requested = None

    def __call__(self, url, params):
        s = int(params["start"])
        self.min_start_requested = s if self.min_start_requested is None else min(self.min_start_requested, s)
        return super().__call__(url, params)


def _daily_candles(start_day: datetime, n: int):
    day = 86400 * 1000
    base = int(start_day.timestamp() * 1000)
    return [_candle(base + i * day, 100.0 + i) for i in range(n)]


def test_fetch_klines_incremental_no_refetch_of_old_data(tmp_path):
    """Re-fetching an already-covered range must not request old candles —
    at most it refreshes the trailing (possibly-unfinalized) candle."""
    candles = _daily_candles(datetime(2026, 1, 1, tzinfo=UTC), 31)
    spec = KlineFetchSpec(
        symbol="BTCUSDT", interval="D1",
        start=date(2026, 1, 1), end=date(2026, 1, 31),
        out_dir=tmp_path / "k",
    )
    fetch_klines_rest(spec, http_get=_FakeBybit(candles), inter_page_sleep_s=0)

    # Second fetch over the same range: never asks for anything before the last
    # stored candle (Jan 31). Data stays intact and deduplicated.
    fake2 = _TrackingBybit(candles)
    written = fetch_klines_rest(spec, http_get=fake2, inter_page_sleep_s=0)
    jan31_ms = int(datetime(2026, 1, 31, tzinfo=UTC).timestamp() * 1000)
    if fake2.calls:  # a single trailing-refresh call is allowed
        assert fake2.min_start_requested >= jan31_ms
    df = pd.read_parquet(written[0])
    assert len(df) == 31
    assert not df["ts"].duplicated().any()


def test_fetch_klines_incremental_skips_when_fully_covered(tmp_path):
    """When the latest stored candle reaches end-of-range, skip network entirely."""
    # Use minute candles ending exactly at the range boundary so 'latest >= end'.
    out = tmp_path / "k"
    base = datetime(2026, 1, 1, tzinfo=UTC)
    minute = 60 * 1000
    base_ms = int(base.timestamp() * 1000)
    # candles covering Jan 1 00:00 .. 23:59
    candles = [_candle(base_ms + i * minute, 100.0) for i in range(24 * 60)]
    spec = KlineFetchSpec(
        symbol="BTCUSDT", interval="M1",
        start=date(2026, 1, 1), end=date(2026, 1, 1), out_dir=out,
    )
    fetch_klines_rest(spec, http_get=_FakeBybit(candles), inter_page_sleep_s=0)
    # last candle is 23:59, end_ms is 23:59:59 → latest >= end → full skip
    fake2 = _TrackingBybit(candles)
    written = fetch_klines_rest(spec, http_get=fake2, inter_page_sleep_s=0)
    assert fake2.calls == 0
    assert len(written) == 1


def test_fetch_klines_incremental_fetches_only_tail(tmp_path):
    """Have data up to the 15th → only the 16th-onward gets requested."""
    out = tmp_path / "k"
    # On disk: 1..15 Jan.
    first_half = _daily_candles(datetime(2026, 1, 1, tzinfo=UTC), 15)
    spec_half = KlineFetchSpec(
        symbol="BTCUSDT", interval="D1",
        start=date(2026, 1, 1), end=date(2026, 1, 15), out_dir=out,
    )
    fetch_klines_rest(spec_half, http_get=_FakeBybit(first_half), inter_page_sleep_s=0)

    # Now request the full month; server has all 31 days.
    full_month = _daily_candles(datetime(2026, 1, 1, tzinfo=UTC), 31)
    fake = _TrackingBybit(full_month)
    spec_full = KlineFetchSpec(
        symbol="BTCUSDT", interval="D1",
        start=date(2026, 1, 1), end=date(2026, 1, 31), out_dir=out,
    )
    written = fetch_klines_rest(spec_full, http_get=fake, inter_page_sleep_s=0)

    # It resumed from the 15th (inclusive) — never asked for anything before it.
    jan15_ms = int(datetime(2026, 1, 15, tzinfo=UTC).timestamp() * 1000)
    assert fake.calls > 0
    assert fake.min_start_requested >= jan15_ms
    # Final file has the whole month, deduplicated.
    df = pd.read_parquet(written[0])
    assert len(df) == 31
    assert df["ts"].is_monotonic_increasing
    assert not df["ts"].duplicated().any()


def test_fetch_klines_force_refetches_whole_range(tmp_path):
    out = tmp_path / "k"
    candles = _daily_candles(datetime(2026, 1, 1, tzinfo=UTC), 31)
    spec = KlineFetchSpec(
        symbol="BTCUSDT", interval="D1",
        start=date(2026, 1, 1), end=date(2026, 1, 31), out_dir=out,
    )
    fetch_klines_rest(spec, http_get=_FakeBybit(candles), inter_page_sleep_s=0)

    # force=True ignores on-disk data and asks from the very start again.
    fake = _TrackingBybit(candles)
    fetch_klines_rest(spec, http_get=fake, inter_page_sleep_s=0, force=True)
    jan1_ms = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)
    assert fake.calls > 0
    assert fake.min_start_requested <= jan1_ms


def test_fetch_klines_rest_empty_result(tmp_path):
    fake = _FakeBybit([])
    spec = KlineFetchSpec(
        symbol="ETHUSDT", interval="M5",
        start=date(2026, 1, 1), end=date(2026, 1, 2),
        out_dir=tmp_path / "k",
    )
    written = fetch_klines_rest(spec, http_get=fake, inter_page_sleep_s=0)
    assert written == []


def test_fetch_klines_rest_propagates_api_error(tmp_path):
    def bad(url, params):
        return {"retCode": 10001, "retMsg": "bad request", "result": {}}

    spec = KlineFetchSpec(
        symbol="BTCUSDT", interval="M5",
        start=date(2026, 1, 1), end=date(2026, 1, 2),
        out_dir=tmp_path / "k",
    )
    with pytest.raises(RuntimeError):
        fetch_klines_rest(spec, http_get=bad, retries=1, inter_page_sleep_s=0)


# ===== crypto instrument builder ============================================

def test_build_crypto_instrument_linear():
    from algotrading_platform.data.catalog import build_crypto_instrument

    sample = pd.DataFrame({"close": ["100.12", "100.50", "99.99"]})
    inst = build_crypto_instrument("BTCUSDT", product_type="linear", sample=sample)
    assert str(inst.id) == "BTCUSDT-LINEAR.BYBIT"
    assert inst.price_precision == 2


def test_build_crypto_instrument_spot():
    from algotrading_platform.data.catalog import build_crypto_instrument

    sample = pd.DataFrame({"close": ["0.5000"]})
    inst = build_crypto_instrument("XRPUSDT", product_type="spot", sample=sample)
    assert str(inst.id) == "XRPUSDT.BYBIT"


def test_build_crypto_instrument_bad_symbol():
    from algotrading_platform.data.catalog import build_crypto_instrument

    # No known quote currency suffix → unparseable.
    with pytest.raises(ValueError):
        build_crypto_instrument("BTCFOO", product_type="linear")


def test_build_crypto_instrument_crypto_crypto():
    """ETHBTC is a crypto-crypto spot pair (quote=BTC, not a dollar)."""
    from algotrading_platform.data.catalog import build_crypto_instrument

    sample = pd.DataFrame({"close": ["0.02697", "0.02701"]})
    inst = build_crypto_instrument("ETHBTC", product_type="spot", sample=sample)
    assert str(inst.id) == "ETHBTC.BYBIT"
    assert str(inst.base_currency) == "ETH"
    assert str(inst.quote_currency) == "BTC"


def test_build_crypto_instrument_inverse_usd():
    """BTCUSD is a coin-margined inverse perp; settles in BTC."""
    from algotrading_platform.data.catalog import build_crypto_instrument

    sample = pd.DataFrame({"close": ["64000.0"]})
    inst = build_crypto_instrument("BTCUSD", product_type="inverse", sample=sample)
    assert str(inst.id) == "BTCUSD-INVERSE.BYBIT"
    assert inst.is_inverse is True
    assert str(inst.settlement_currency) == "BTC"


# ===== quote/category inference =============================================

@pytest.mark.parametrize(
    "symbol,base,quote,category",
    [
        ("BTCUSDT", "BTC", "USDT", "linear"),
        ("ETHUSDC", "ETH", "USDC", "linear"),
        ("BTCUSD", "BTC", "USD", "inverse"),
        ("ETHBTC", "ETH", "BTC", "spot"),
        ("SOLUSDT", "SOL", "USDT", "linear"),
    ],
)
def test_split_and_infer(symbol, base, quote, category):
    from algotrading_platform.data.catalog import infer_product_type, split_base_quote

    assert split_base_quote(symbol) == (base, quote)
    assert infer_product_type(symbol) == category


def test_split_base_quote_unknown():
    from algotrading_platform.data.catalog import split_base_quote

    with pytest.raises(ValueError):
        split_base_quote("BTCFOO")


def test_infer_product_type_explicit_wins():
    from algotrading_platform.data.catalog import infer_product_type

    # explicit override beats the symbol-based default
    assert infer_product_type("BTCUSDT", "spot") == "spot"


# ===== catalog crypto ingest (end-to-end, local) ============================

def test_ingest_klines_to_nautilus(tmp_path):
    from algotrading_platform.data.catalog import CatalogManager

    mgr = CatalogManager(root=tmp_path / ".algoplat")
    raw_dir = mgr.raw_klines_dir("BTCUSDT", "M5")
    # build a small month of 5-min candles
    base = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for i in range(50):
        ts = base.timestamp() + i * 300
        rows.append(
            {
                "ts": datetime.fromtimestamp(ts, tz=UTC),
                "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i,
                "close": 100.5 + i, "volume": 5.0, "symbol": "BTCUSDT",
            }
        )
    pd.DataFrame(rows).to_parquet(raw_dir / "2026-01.parquet", index=False)

    n = mgr.ingest_klines_to_nautilus("BTCUSDT", "M5", product_type="linear")
    assert n == 50

    catalog = mgr.get_nautilus_catalog()
    instruments = catalog.instruments()
    assert any(str(i.id) == "BTCUSDT-LINEAR.BYBIT" for i in instruments)
