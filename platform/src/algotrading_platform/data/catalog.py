"""ParquetDataCatalog wrapper.

Two layers of storage:
  raw/<SYMBOL>/ticks/YYYY-MM.parquet   <- fetched from Dukascopy as flat parquet
  catalog/                              <- Nautilus' ParquetDataCatalog (after wrangling)

The wrangler step converts raw parquet -> Nautilus QuoteTick objects and writes them
in Nautilus' native format. Backtests read from the catalog directly.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)


def default_root() -> Path:
    return Path(os.environ.get("ALGOPLAT_HOME", Path.home() / ".algoplat"))


class CatalogManager:
    def __init__(self, root: Path | None = None):
        self.root = root or default_root()
        self.raw_dir = self.root / "raw"
        self.catalog_dir = self.root / "catalog"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.catalog_dir.mkdir(parents=True, exist_ok=True)

    def raw_ticks_dir(self, symbol: str) -> Path:
        d = self.raw_dir / symbol.upper() / "ticks"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def list_raw_ticks(self, symbol: str) -> list[Path]:
        return sorted(self.raw_ticks_dir(symbol).glob("*.parquet"))

    def load_raw_ticks_df(self, symbol: str) -> pd.DataFrame:
        files = self.list_raw_ticks(symbol)
        if not files:
            return pd.DataFrame()
        frames = [pd.read_parquet(f) for f in files]
        df = pd.concat(frames, ignore_index=True)
        df["ts"] = pd.to_datetime(df["ts"], utc=True)
        df = df.sort_values("ts").reset_index(drop=True)
        return df

    def ingest_to_nautilus(self, symbol: str, *, months: list[str] | None = None) -> int:
        """Convert raw monthly parquet files to Nautilus QuoteTick objects in the catalog.

        Lazy imports so this only runs when nautilus-trader is available.
        Dukascopy parquet schema: ts, bidPrice, askPrice, bidVolume, askVolume, symbol.
        Nautilus' QuoteTickDataWrangler wants columns: bid, ask, bid_size, ask_size,
        with a DatetimeIndex.
        """
        from nautilus_trader.persistence.catalog import ParquetDataCatalog
        from nautilus_trader.persistence.wranglers import QuoteTickDataWrangler
        from nautilus_trader.test_kit.providers import TestInstrumentProvider

        instrument = TestInstrumentProvider.default_fx_ccy(_pair_with_slash(symbol))
        wrangler = QuoteTickDataWrangler(instrument=instrument)
        catalog = ParquetDataCatalog(self.catalog_dir)
        # Persist the instrument so backtest can resolve it via catalog.instruments().
        # Idempotent: write_data on an existing instrument simply overwrites.
        catalog.write_data([instrument])

        files = self.list_raw_ticks(symbol)
        if months:
            wanted = set(months)
            files = [f for f in files if f.stem in wanted]
        if not files:
            log.warning("no raw ticks for %s (months=%s)", symbol, months)
            return 0

        total = 0
        for f in files:
            log.info("ingesting %s", f.name)
            df = pd.read_parquet(f)
            df["ts"] = pd.to_datetime(df["ts"], utc=True)
            wdf = df.set_index("ts")[["bidPrice", "askPrice", "bidVolume", "askVolume"]].rename(
                columns={
                    "bidPrice": "bid",
                    "askPrice": "ask",
                    "bidVolume": "bid_size",
                    "askVolume": "ask_size",
                }
            )
            ticks = wrangler.process(wdf)
            catalog.write_data(ticks)
            total += len(ticks)
        log.info("ingested %d ticks for %s across %d files", total, symbol, len(files))
        return total

    # ----- crypto klines (Bybit) ------------------------------------------
    def raw_klines_dir(self, symbol: str, interval: str) -> Path:
        d = self.raw_dir / symbol.upper() / f"klines_{interval.upper()}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def list_raw_klines(self, symbol: str, interval: str) -> list[Path]:
        return sorted(self.raw_klines_dir(symbol, interval).glob("*.parquet"))

    def ingest_klines_to_nautilus(
        self,
        symbol: str,
        interval: str,
        *,
        product_type: str = "linear",
        months: list[str] | None = None,
    ) -> int:
        """Convert raw Bybit kline parquet -> Nautilus ``Bar`` objects in the catalog.

        Raw schema: ts, open, high, low, close, volume, symbol. Nautilus'
        ``BarDataWrangler`` wants columns open/high/low/close/volume on a
        DatetimeIndex. Bars are LAST-price, EXTERNAL aggregation.
        """
        from nautilus_trader.model.data import BarType
        from nautilus_trader.persistence.catalog import ParquetDataCatalog
        from nautilus_trader.persistence.wranglers import BarDataWrangler

        files = self.list_raw_klines(symbol, interval)
        if months:
            wanted = set(months)
            files = [f for f in files if f.stem in wanted]
        if not files:
            log.warning("no raw klines for %s %s (months=%s)", symbol, interval, months)
            return 0

        # peek at the data to infer price precision before building the instrument
        sample = pd.read_parquet(files[0])
        instrument = build_crypto_instrument(symbol, product_type=product_type, sample=sample)
        bar_type = BarType.from_str(
            f"{instrument.id}-{_nautilus_bar_spec(interval)}-LAST-EXTERNAL"
        )
        wrangler = BarDataWrangler(bar_type=bar_type, instrument=instrument)

        catalog = ParquetDataCatalog(self.catalog_dir)
        catalog.write_data([instrument])

        total = 0
        for f in files:
            log.info("ingesting klines %s", f.name)
            df = pd.read_parquet(f)
            df["ts"] = pd.to_datetime(df["ts"], utc=True)
            wdf = df.set_index("ts")[["open", "high", "low", "close", "volume"]]
            bars = wrangler.process(wdf)
            catalog.write_data(bars)
            total += len(bars)
        log.info("ingested %d bars for %s %s across %d files", total, symbol, interval, len(files))
        return total

    def has_catalog_bars(self, instrument_id: str) -> bool:
        """True if the Nautilus catalog holds Bar data for this instrument.

        Used by the backtester to decide between the FX quote-tick path and the
        crypto external-bar path.
        """
        bar_root = self.catalog_dir / "data" / "bar"
        if not bar_root.exists():
            return False
        return any(instrument_id in p.name for p in bar_root.iterdir())

    def get_nautilus_catalog(self):
        from nautilus_trader.persistence.catalog import ParquetDataCatalog
        return ParquetDataCatalog(self.catalog_dir)

    def coverage_report(self, symbol: str) -> dict:
        """Quick health check: list months present and detect gaps."""
        files = self.list_raw_ticks(symbol)
        months = [f.stem for f in files]
        return {
            "symbol": symbol.upper(),
            "months_present": months,
            "n_files": len(files),
            "first": months[0] if months else None,
            "last": months[-1] if months else None,
        }


def _pair_with_slash(symbol: str) -> str:
    s = symbol.upper().replace("/", "")
    return f"{s[:3]}/{s[3:]}"


# ===== crypto instrument construction (Bybit) ===============================

_NAUTILUS_BAR_SPEC = {
    "M1": "1-MINUTE", "M3": "3-MINUTE", "M5": "5-MINUTE", "M15": "15-MINUTE",
    "M30": "30-MINUTE", "H1": "1-HOUR", "H2": "2-HOUR", "H4": "4-HOUR",
    "H6": "6-HOUR", "H12": "12-HOUR", "D1": "1-DAY", "W1": "1-WEEK",
}


def _nautilus_bar_spec(interval: str) -> str:
    spec = _NAUTILUS_BAR_SPEC.get(interval.upper())
    if spec is None:
        raise ValueError(f"unsupported interval {interval!r}; known: {sorted(_NAUTILUS_BAR_SPEC)}")
    return spec


# Known quote currencies on Bybit, ordered LONGEST-FIRST so e.g. "USDT" is
# matched before "USD" (both are suffixes of BTCUSDT). USD (no T/C) implies an
# inverse / coin-margined contract.
_QUOTE_CURRENCIES = ("USDT", "USDC", "USDE", "DAI", "BTC", "ETH", "EUR", "USD")


def split_base_quote(symbol: str) -> tuple[str, str]:
    """Split a Bybit symbol like ``ETHBTC`` / ``BTCUSDT`` / ``BTCUSD`` into
    ``(base, quote)`` using the known quote-currency table."""
    sym = symbol.upper().replace("/", "")
    for q in _QUOTE_CURRENCIES:
        if sym.endswith(q) and len(sym) > len(q):
            return sym[: -len(q)], q
    raise ValueError(
        f"cannot parse base/quote from crypto symbol {symbol!r} "
        f"(known quotes: {', '.join(_QUOTE_CURRENCIES)})"
    )


def infer_product_type(symbol: str, explicit: str | None = None) -> str:
    """Resolve the Bybit product category from the quote currency.

    An explicit value always wins. Otherwise, matching Bybit's market structure:
      * USDT / USDC quote  → ``linear``  (USDT/USDC-margined perpetuals)
      * USD quote          → ``inverse`` (coin-margined perpetuals, e.g. BTCUSD)
      * any other quote    → ``spot``    (crypto-crypto like ETHBTC trades on spot;
                                          Bybit has no BTC/ETH-quoted perpetuals)
    """
    if explicit:
        return explicit.lower()
    _, quote = split_base_quote(symbol)
    if quote in ("USDT", "USDC", "USDE", "DAI"):
        return "linear"
    if quote == "USD":
        return "inverse"
    return "spot"


def _infer_price_precision(sample: pd.DataFrame) -> int:
    """Number of decimals in the close price column (clamped to [1, 8])."""
    try:
        vals = sample["close"].astype(str).head(200)
        decimals = max((len(v.split(".")[1].rstrip("0")) for v in vals if "." in v), default=2)
    except Exception:
        decimals = 2
    return max(1, min(8, decimals or 2))


def build_crypto_instrument(symbol: str, *, product_type: str = "linear", sample=None):
    """Build a Nautilus crypto instrument for backtest ingest.

    Parses ``<BASE><QUOTE>`` against the known quote-currency table, so USDT,
    USDC, USD (inverse), BTC, ETH etc. all work (e.g. BTCUSDT, ETHBTC, BTCUSD).
    ``linear``/``inverse`` → ``CryptoPerpetual``; ``spot`` → ``CurrencyPair``.
    Precision is inferred from a data sample; margins/fees use conservative
    Bybit-like defaults adequate for backtests. For exact venue rules, the live
    adapter's instrument provider is authoritative — this is the offline
    backtest counterpart.
    """
    from decimal import Decimal

    from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
    from nautilus_trader.model.instruments import CryptoPerpetual, CurrencyPair
    from nautilus_trader.model.objects import Currency, Money, Price, Quantity

    sym = symbol.upper().replace("/", "")
    base_str, quote_str = split_base_quote(sym)
    base = Currency.from_str(base_str)
    quote = Currency.from_str(quote_str)
    price_prec = _infer_price_precision(sample) if sample is not None else 2
    price_increment = Price(10 ** (-price_prec), price_prec)
    size_increment = Quantity.from_str("0.001")
    pt = product_type.lower()

    if pt == "spot":
        instrument_id = InstrumentId(symbol=Symbol(sym), venue=Venue("BYBIT"))
        return CurrencyPair(
            instrument_id=instrument_id,
            raw_symbol=Symbol(sym),
            base_currency=base,
            quote_currency=quote,
            price_precision=price_prec,
            size_precision=3,
            price_increment=price_increment,
            size_increment=size_increment,
            lot_size=None,
            max_quantity=None,
            min_quantity=None,
            max_notional=None,
            min_notional=Money(1.0, quote),
            max_price=None,
            min_price=None,
            margin_init=Decimal("0"),
            margin_maint=Decimal("0"),
            maker_fee=Decimal("0.001"),
            taker_fee=Decimal("0.001"),
            ts_event=0,
            ts_init=0,
        )

    # linear / inverse perpetual
    is_inverse = pt == "inverse"
    # Inverse (coin-margined) perps settle in the BASE currency; linear in quote.
    settlement = base if is_inverse else quote
    label = "LINEAR" if pt == "linear" else "INVERSE"
    instrument_id = InstrumentId(symbol=Symbol(f"{sym}-{label}"), venue=Venue("BYBIT"))
    return CryptoPerpetual(
        instrument_id=instrument_id,
        raw_symbol=Symbol(sym),
        base_currency=base,
        quote_currency=quote,
        settlement_currency=settlement,
        is_inverse=is_inverse,
        price_precision=price_prec,
        price_increment=price_increment,
        size_precision=3,
        size_increment=size_increment,
        max_quantity=None,
        min_quantity=Quantity.from_str("0.001"),
        max_notional=None,
        min_notional=Money(1.0, settlement),
        max_price=None,
        min_price=None,
        margin_init=Decimal("0.1"),
        margin_maint=Decimal("0.05"),
        maker_fee=Decimal("0.0002"),
        taker_fee=Decimal("0.00055"),
        ts_event=0,
        ts_init=0,
    )
