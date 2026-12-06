"""Builds Nautilus instruments from MT5 symbol specs.

FX-calculated symbols with a known base currency (EURUSD, XAUUSD, ...) become
CurrencyPair; everything else (index / energy / stock CFDs) becomes Cfd.
Quantities are always lots x contract size -- base-currency units for FX
(EURUSD: 0.01 lot = 1000 units), contract units for CFDs -- so Nautilus' PnL
(quantity x price move) equals MT5's; the execution client converts back to
lots with the symbol's contract size.
"""
from __future__ import annotations

from decimal import Decimal

from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.config import InstrumentProviderConfig
from nautilus_trader.model.enums import AssetClass
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import Cfd, CurrencyPair
from nautilus_trader.model.objects import Currency, Price, Quantity

from .common import instrument_id
from .gateway import MT5Gateway


_CALC_FOREX, _CALC_FOREX_NO_LEVERAGE, _CALC_CFDINDEX = 0, 5, 3
_METALS = {"XAU", "XAG", "XPT", "XPD"}


def _decimals(x: Decimal) -> int:
    return max(0, -x.normalize().as_tuple().exponent)


def _known_currency(code: str) -> Currency | None:
    try:
        return Currency.from_str(code, strict=True) if code else None
    except ValueError:
        return None


def _asset_class(si, base: Currency | None) -> AssetClass:
    path = (getattr(si, "path", "") or "").lower()
    if (base is not None and base.code in _METALS) or "metal" in path:
        return AssetClass.COMMODITY
    if getattr(si, "trade_calc_mode", 0) == _CALC_CFDINDEX or "indic" in path or "index" in path:
        return AssetClass.INDEX
    if any(k in path for k in ("energ", "commod", "oil")):
        return AssetClass.COMMODITY
    if any(k in path for k in ("stock", "share", "equit")):
        return AssetClass.EQUITY
    if "crypto" in path:
        return AssetClass.CRYPTOCURRENCY
    return AssetClass.ALTERNATIVE


class MT5InstrumentProvider(InstrumentProvider):
    def __init__(self, gateway: MT5Gateway, symbols: tuple[str, ...],
                 config: InstrumentProviderConfig | None = None):
        if config is None or not (config.load_all or config.load_ids):
            config = InstrumentProviderConfig(load_all=True)    # load the configured symbols
        super().__init__(config=config)
        self._gw = gateway
        self._symbols = tuple(symbols)
        self.contract_size: dict[InstrumentId, float] = {}
        self.volume_step: dict[InstrumentId, float] = {}
        self.leverage: int | None = None

    async def load_all_async(self, filters: dict | None = None) -> None:
        for sym in self._symbols:
            await self.load_symbol(sym)

    async def load_ids_async(self, instrument_ids: list[InstrumentId], filters: dict | None = None) -> None:
        for iid in instrument_ids:
            await self.load_symbol(iid.symbol.value)

    async def load_async(self, instrument_id: InstrumentId, filters: dict | None = None) -> None:
        await self.load_symbol(instrument_id.symbol.value)

    async def load_symbol(self, symbol: str):
        if not await self._gw.call("symbol_select", symbol, True):
            raise ValueError(f"MT5 symbol {symbol!r} not available")
        si = await self._gw.call("symbol_info", symbol)
        if si is None:
            raise ValueError(f"MT5 symbol_info({symbol!r}) returned None")
        if self.leverage is None:
            ai = await self._gw.call("account_info")
            self.leverage = int(ai.leverage) if ai and ai.leverage else 1
        iid = instrument_id(symbol)
        cs = Decimal(str(si.trade_contract_size))
        step_units = Decimal(str(si.volume_step)) * cs
        size_prec = max(_decimals(step_units), _decimals(Decimal(str(si.volume_min)) * cs))
        tick = si.trade_tick_size or si.point
        margin = Decimal(1) / Decimal(self.leverage)
        common = dict(
            instrument_id=iid,
            raw_symbol=Symbol(symbol),
            quote_currency=Currency.from_str(si.currency_profit),
            price_precision=si.digits,
            size_precision=size_prec,
            price_increment=Price(tick, si.digits),
            size_increment=Quantity(step_units, size_prec),
            lot_size=Quantity(cs, size_prec),
            max_quantity=Quantity(Decimal(str(si.volume_max)) * cs, size_prec),
            min_quantity=Quantity(Decimal(str(si.volume_min)) * cs, size_prec),
            max_notional=None, min_notional=None, max_price=None, min_price=None,
            margin_init=margin, margin_maint=margin,
            maker_fee=Decimal(0), taker_fee=Decimal(0),
            ts_event=0, ts_init=0,
            info={"mt5_digits": si.digits, "mt5_contract_size": float(cs),
                  "mt5_calc_mode": getattr(si, "trade_calc_mode", 0)},
        )
        base = _known_currency(si.currency_base)
        if getattr(si, "trade_calc_mode", 0) in (_CALC_FOREX, _CALC_FOREX_NO_LEVERAGE) and base is not None:
            inst = CurrencyPair(base_currency=base, **common)
        else:
            inst = Cfd(asset_class=_asset_class(si, base), base_currency=base, **common)
        self.add(inst)
        self.contract_size[iid] = float(cs)
        self.volume_step[iid] = float(si.volume_step)
        return inst
