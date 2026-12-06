import asyncio

from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import LiveClock, MessageBus
from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.data.messages import (
    SubscribeBars,
    SubscribeQuoteTicks,
    SubscribeTradeTicks,
    UnsubscribeQuoteTicks,
    UnsubscribeTradeTicks,
)
from nautilus_trader.live.data_client import LiveMarketDataClient
from nautilus_trader.model.data import QuoteTick
from nautilus_trader.model.identifiers import ClientId, InstrumentId, Symbol, Venue
from nautilus_trader.model.objects import Price, Quantity

from algotrading_platform.adapters.mt5.client import MT5Client


class MT5DataClient(LiveMarketDataClient):
    """
    Market data client for MetaTrader 5 (Docker-compatible).
    Uses polling to get ticks from the terminal.
    """
    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        client_id: ClientId,
        msgbus: MessageBus,
        cache: Cache,
        clock: LiveClock,
        instrument_provider: InstrumentProvider,
        mt5_client: MT5Client,
        venue: Venue,
        polling_interval_ms: int = 10,
    ):
        super().__init__(
            loop=loop,
            client_id=client_id,
            venue=venue,
            msgbus=msgbus,
            cache=cache,
            clock=clock,
            instrument_provider=instrument_provider,
        )
        self._mt5 = mt5_client
        self._polling_interval = polling_interval_ms / 1000.0
        self._subscribed_symbols: set[str] = set()
        self._is_running = False
        self._data_task: asyncio.Task | None = None
        self._last_tick_time: dict[str, int] = {}

    async def _connect(self):
        if not self._mt5.connected:
            if not self._mt5.connect():
                raise ConnectionError("Failed to connect to the MT5 terminal (Docker)")

        self._is_running = True
        self._data_task = asyncio.create_task(self._data_loop())
        self._log.info("MT5 data client (Docker) connected, polling loop started")

    async def _disconnect(self):
        self._is_running = False
        if self._data_task:
            self._data_task.cancel()
            try:
                await self._data_task
            except asyncio.CancelledError:
                pass
        self._mt5.disconnect()
        self._log.info("MT5 data client disconnected")

    async def _subscribe_trade_ticks(self, command: SubscribeTradeTicks):
        symbol = self._instrument_provider.get_symbol(command.instrument_id)
        if symbol:
            self._subscribed_symbols.add(symbol)
            self._log.info(f"Subscribed to trade ticks: {symbol}")

    async def _unsubscribe_trade_ticks(self, command: UnsubscribeTradeTicks):
        pass

    async def _subscribe_quote_ticks(self, command: SubscribeQuoteTicks):
        symbol = self._instrument_provider.get_symbol(command.instrument_id)
        if symbol:
            self._subscribed_symbols.add(symbol)
            self._log.info(f"Subscribed to quotes: {symbol}")

    async def _unsubscribe_quote_ticks(self, command: UnsubscribeQuoteTicks):
        pass


    async def _subscribe_bars(self, command: SubscribeBars):
        """
        Nautilus can aggregate bars from ticks itself.
        For live trading via MT5 it is recommended to subscribe to ticks,
        and Nautilus will build bars of the needed timeframe from them.
        """
        symbol_str = command.instrument_id.symbol.value
        self._instrument_provider.find(command.instrument_id)
        self._subscribed_symbols.add(symbol_str)
        self._log.info(f"Subscribing to bars for {symbol_str} (will be aggregated from ticks)")

    async def _data_loop(self):
        """Main market data polling loop."""
        while self._is_running:
            try:
                if not self._subscribed_symbols:
                    await asyncio.sleep(0.5)
                    continue

                for symbol_str in list(self._subscribed_symbols):
                    tick_data = self._mt5.get_tick(symbol_str)
                    if not tick_data:
                        continue

                    # Check whether the tick time changed, to avoid sending duplicates
                    ts_msc = tick_data.time_msc
                    if symbol_str in self._last_tick_time and self._last_tick_time[symbol_str] == ts_msc:
                        continue

                    self._last_tick_time[symbol_str] = ts_msc

                    instrument_id = InstrumentId(Symbol(symbol_str), self.venue)
                    instrument = self._instrument_provider.find(instrument_id)
                    if not instrument:
                        continue

                    # MT5 time_msc in milliseconds -> Nautilus in nanoseconds
                    ts_event = int(ts_msc * 1_000_000)

                    quote_tick = QuoteTick(
                        instrument_id=instrument_id,
                        ts_event=ts_event,
                        ts_init=self._clock.timestamp_ns(),
                        bid_price=Price(tick_data.bid, instrument.price_precision),
                        ask_price=Price(tick_data.ask, instrument.price_precision),
                        bid_size=Quantity.from_int(1000000), # Market depth is usually unavailable in MT5
                        ask_size=Quantity.from_int(1000000),
                    )
                    self._handle_data_py(quote_tick)

                await asyncio.sleep(self._polling_interval)
            except Exception as e:
                self._log.error(f"Error in MT5 data loop: {e}")
                await asyncio.sleep(1.0)
