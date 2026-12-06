import logging

from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import CurrencyPair
from nautilus_trader.model.objects import Price, Quantity

from algotrading_platform.adapters.mt5.client import MT5Client


class MT5InstrumentProvider(InstrumentProvider):
    """
    Instrument provider for MetaTrader 5.
    Automatically loads symbol specifications directly from the MT5 terminal.
    """
    def __init__(self, client: MT5Client, venue: Venue):
        super().__init__()
        self._client = client
        self._venue = venue
        self._log = logging.getLogger(__name__)

    def load_all(self):
        """Not implemented for MT5, since the symbol list can contain thousands of entries."""
        pass

    def get_symbol(self, instrument_id: InstrumentId) -> str | None:
        """Returns the string symbol for the MT5 API."""
        return instrument_id.symbol.value


    def find(self, instrument_id: InstrumentId) -> CurrencyPair | None:
        """
        Looks up and creates an Instrument object for the given InstrumentId.
        For now the focus is on currency pairs (Forex).
        """
        # First check the cache via the base class
        instrument = super().find(instrument_id)
        if instrument:
            return instrument

        symbol_str = instrument_id.symbol.value
        info = self._client.get_symbol_info(symbol_str)

        if info is None:
            self._log.warning(f"Symbol {symbol_str} not found in MT5")
            return None

        # Create a CurrencyPair for Forex.
        # MT5 provides all the needed details:
        # - digits: number of decimal places (for price precision)
        # - trade_contract_size: contract size (usually 100,000 per lot)

        # Assume the symbol has a format like "EURUSD"
        from nautilus_trader.model import currencies
        try:
            base_currency = getattr(currencies, symbol_str[:3])
            quote_currency = getattr(currencies, symbol_str[3:])
        except AttributeError:
            self._log.warning(f"Currency for {symbol_str} not found in the Nautilus registry, using USD")
            base_currency = currencies.USD
            quote_currency = currencies.USD

        volume_min = getattr(info, "volume_min", 0.01)
        volume_max = getattr(info, "volume_max", 100.0)

        instrument = CurrencyPair(
            instrument_id=instrument_id,
            raw_symbol=Symbol(symbol_str),
            base_currency=base_currency,
            quote_currency=quote_currency,
            price_precision=info.digits,
            size_precision=2, # Standard for MT5 lots (0.01)
            price_increment=Price(10**-info.digits, info.digits),
            size_increment=Quantity.from_str("0.01"), # lot step of 0.01
            ts_event=0,
            ts_init=0,
            lot_size=Quantity.from_int(int(info.trade_contract_size)),
            min_quantity=Quantity.from_int(int(volume_min * info.trade_contract_size)),
            max_quantity=Quantity.from_int(int(volume_max * info.trade_contract_size)),
        )

        self.add(instrument)
        return instrument
