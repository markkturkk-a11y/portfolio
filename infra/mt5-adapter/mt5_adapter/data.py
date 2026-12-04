"""MT5 market data client: closed bars, quotes, and bar / quote history, by polling.

Bars: MT5's newest row of copy_rates_from_pos() is the bar still forming, so a
bar is emitted once a newer one exists. Emitted Nautilus bars are stamped at
their CLOSE (ts_event = open + bar length, in real UTC), the Nautilus
convention. MT5 bars are built from BID prices -> use price type BID. After a
stall (terminal or network outage) every missed bar is sent, in order, so a
subscriber's state never skips a bar.

Quotes: each poll fetches every tick since the previous one (copy_ticks_from),
so subscribers -- e.g. a sandbox execution client simulating fills -- see the
whole bid/ask path, not samples of it.
"""
from __future__ import annotations

import asyncio

import pandas as pd
from nautilus_trader.data.messages import (
    RequestBars, RequestInstrument, RequestQuoteTicks, SubscribeBars, SubscribeInstrument,
    SubscribeInstruments, SubscribeQuoteTicks, UnsubscribeBars, UnsubscribeInstrument,
    UnsubscribeInstruments, UnsubscribeQuoteTicks,
)
from nautilus_trader.live.data_client import LiveMarketDataClient
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.enums import AggregationSource, PriceType
from nautilus_trader.model.identifiers import ClientId
from nautilus_trader.model.objects import Quantity

from .common import VENUE, ServerTime, timeframe
from .config import MT5DataClientConfig
from .gateway import MT5Gateway
from .providers import MT5InstrumentProvider

_NS = 1_000_000_000
_MAX_BARS = 50_000          # history / catch-up depth cap per call
_MAX_TICKS = 200_000


class MT5DataClient(LiveMarketDataClient):
    def __init__(self, loop, gateway: MT5Gateway, msgbus, cache, clock,
                 instrument_provider: MT5InstrumentProvider, config: MT5DataClientConfig,
                 name: str | None = None):
        super().__init__(loop=loop, client_id=ClientId(name or "MT5"), venue=VENUE,
                         msgbus=msgbus, cache=cache, clock=clock,
                         instrument_provider=instrument_provider, config=config)
        self._gw = gateway
        self._cfg = config
        self._time = ServerTime(config.server_timezone)
        self._bar_tasks: dict[BarType, asyncio.Task] = {}
        self._quote_tasks: dict = {}
        self._quote_state: dict = {}
        self._quote_locks: dict = {}
        self._health_task = None

    # ── connection ───────────────────────────────────────────────────────────
    async def _connect(self) -> None:
        await self._gw.connect()
        await self._instrument_provider.initialize()
        for inst in self._instrument_provider.list_all():
            self._handle_data(inst)
        self._log.info(f"Connected, instruments: {[str(i.id) for i in self._instrument_provider.list_all()]}")
        self._health_task = self.create_task(self._health_loop(), log_msg="mt5 health")

    async def _disconnect(self) -> None:
        for t in [*self._bar_tasks.values(), *self._quote_tasks.values(), self._health_task]:
            if t:
                t.cancel()
        self._bar_tasks.clear()
        self._quote_tasks.clear()
        await self._gw.disconnect()

    async def _health_loop(self) -> None:
        """Log when the terminal loses / regains its trade-server connection."""
        up = True
        while True:
            await asyncio.sleep(self._cfg.health_check_secs)
            try:
                now_up = await self._gw.broker_connected()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log.error(f"health check: {e!r}")
                continue
            if now_up is False and up:
                self._log.error("MT5 terminal is NOT connected to the trade server -- no data, no trading")
            elif now_up and not up:
                self._log.info("MT5 terminal reconnected to the trade server")
            up = now_up is not False

    # ── helpers ──────────────────────────────────────────────────────────────
    def _instrument(self, iid):
        inst = self._cache.instrument(iid) or self._instrument_provider.find(iid)
        if inst is None:
            raise ValueError(f"instrument {iid} not loaded (add it to symbols)")
        return inst

    @staticmethod
    def _check_bar_type(bar_type: BarType) -> None:
        if bar_type.aggregation_source != AggregationSource.EXTERNAL:
            raise ValueError(f"{bar_type}: MT5 serves EXTERNAL bars only")
        if bar_type.spec.price_type not in (PriceType.BID, PriceType.LAST):
            raise ValueError(f"{bar_type}: MT5 bars are BID bars")

    def _to_bar(self, bar_type, inst, r, secs: int, ts_init: int | None) -> Bar:
        ts_event = self._time.to_utc_ns(int(r["time"])) + secs * _NS
        return Bar(bar_type,
                   inst.make_price(float(r["open"])), inst.make_price(float(r["high"])),
                   inst.make_price(float(r["low"])), inst.make_price(float(r["close"])),
                   Quantity(float(r["tick_volume"]), inst.size_precision),
                   ts_event, ts_init if ts_init is not None else ts_event)

    def _to_quote(self, inst, size, t, ts_init: int | None) -> QuoteTick:
        ts = self._time.to_utc_ns(int(t["time_msc"]) / 1000)
        return QuoteTick(inst.id, inst.make_price(float(t["bid"])), inst.make_price(float(t["ask"])),
                         size, size, ts, ts_init if ts_init is not None else ts)

    @staticmethod
    def _quote_size(inst) -> Quantity:
        return Quantity(inst.lot_size.as_double() if inst.lot_size else 1, inst.size_precision)

    async def _rates(self, symbol: str, tf_name: str, start: int, count: int):
        rates = await self._gw.call("copy_rates_from_pos", symbol, getattr(self._gw.mt5, tf_name), start, count)
        if rates is None:
            self._log.warning(f"copy_rates_from_pos({symbol}) failed: {await self._gw.last_error()}")
            return []
        return rates

    # ── bars ─────────────────────────────────────────────────────────────────
    async def _subscribe_bars(self, command: SubscribeBars) -> None:
        bar_type = command.bar_type
        self._check_bar_type(bar_type)
        if bar_type in self._bar_tasks:
            return
        self._bar_tasks[bar_type] = self.create_task(self._bar_loop(bar_type), log_msg=f"bars {bar_type}")

    async def _unsubscribe_bars(self, command: UnsubscribeBars) -> None:
        task = self._bar_tasks.pop(command.bar_type, None)
        if task:
            task.cancel()

    async def _bar_loop(self, bar_type: BarType) -> None:
        inst = self._instrument(bar_type.instrument_id)
        tf_name, secs = timeframe(bar_type)
        symbol = inst.raw_symbol.value
        last_open: int | None = None      # server time of the last emitted bar
        while True:
            try:
                count = self._cfg.catchup_bars + 1
                rates = await self._rates(symbol, tf_name, 0, count)
                if last_open is not None and len(rates) >= 2 and int(rates[0]["time"]) > last_open + secs:
                    # a stall: bars may have been skipped -- fetch back to last_open
                    missed = (int(rates[-1]["time"]) - last_open) // secs + 2
                    rates = await self._rates(symbol, tf_name, 0, min(missed, _MAX_BARS))
                    self._log.warning(f"{bar_type}: catching up after a stall "
                                      f"({len(rates)} bars fetched)")
                new = [r for r in rates[:-1]          # the newest row is still forming
                       if last_open is None or int(r["time"]) > last_open]
                if new:
                    await self._poll_quotes(bar_type.instrument_id)
                for r in new:
                    self._handle_data(self._to_bar(bar_type, inst, r, secs, self._clock.timestamp_ns()))
                    last_open = int(r["time"])
            except asyncio.CancelledError:
                raise
            except Exception as e:     # keep polling through terminal hiccups
                self._log.error(f"bar poll {bar_type}: {e!r}")
            await asyncio.sleep(self._cfg.bar_poll_secs)

    async def _request_bars(self, request: RequestBars) -> None:
        bar_type = request.bar_type
        self._check_bar_type(bar_type)
        inst = self._instrument(bar_type.instrument_id)
        tf_name, secs = timeframe(bar_type)
        count = min(request.limit if request.limit and request.limit > 0 else 1000, _MAX_BARS)
        # position 1: skip the bar still forming
        rates = await self._rates(inst.raw_symbol.value, tf_name, 1, count)
        bars = [self._to_bar(bar_type, inst, r, secs, None) for r in rates]
        start = pd.Timestamp(request.start).value if request.start is not None else None
        end = pd.Timestamp(request.end).value if request.end is not None else None
        bars = [b for b in bars if (start is None or b.ts_event >= start) and (end is None or b.ts_event <= end)]
        self._log.info(f"History {bar_type}: {len(bars)} bars")
        self._handle_bars(bar_type, bars, request.id, request.start, request.end, request.params)

    # ── quotes ───────────────────────────────────────────────────────────────
    async def _subscribe_quote_ticks(self, command: SubscribeQuoteTicks) -> None:
        iid = command.instrument_id
        if iid not in self._quote_tasks:
            self._quote_tasks[iid] = self.create_task(self._quote_loop(iid), log_msg=f"quotes {iid}")

    async def _unsubscribe_quote_ticks(self, command: UnsubscribeQuoteTicks) -> None:
        task = self._quote_tasks.pop(command.instrument_id, None)
        self._quote_state.pop(command.instrument_id, None)
        if task:
            task.cancel()

    async def _quote_loop(self, iid) -> None:
        inst = self._instrument(iid)
        last = await self._gw.call("symbol_info_tick", inst.raw_symbol.value)
        # [last time_msc sent, how many ticks with exactly that time_msc were sent]
        self._quote_state[iid] = [int(last.time_msc) if last is not None else 0, 0]
        self._quote_locks[iid] = asyncio.Lock()
        while True:
            try:
                await self._poll_quotes(iid)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log.error(f"quote poll {iid}: {e!r}")
            await asyncio.sleep(self._cfg.quote_poll_secs)

    async def _poll_quotes(self, iid) -> None:
        """Send every tick since the last one sent. Also called right before a
        bar goes out, so quote subscribers (a sandbox venue) have seen the bar's
        whole price path before any order a strategy places on that bar."""
        state = self._quote_state.get(iid)
        if state is None:
            return                           # no quote subscription
        async with self._quote_locks[iid]:
            inst = self._instrument(iid)
            size = self._quote_size(inst)
            last_msc, dup = state
            ticks = await self._gw.call("copy_ticks_from", inst.raw_symbol.value, last_msc // 1000,
                                        _MAX_TICKS, self._gw.mt5.COPY_TICKS_INFO)
            if ticks is None:
                self._log.warning(f"copy_ticks_from({inst.raw_symbol}) failed: {await self._gw.last_error()}")
                return
            seen_at_last = 0
            for t in ticks:
                msc = int(t["time_msc"])
                if msc < last_msc:
                    continue
                if msc == last_msc:
                    seen_at_last += 1
                    if seen_at_last <= dup:
                        continue
                if t["bid"] <= 0 or t["ask"] <= 0:
                    continue
                self._handle_data(self._to_quote(inst, size, t, self._clock.timestamp_ns()))
                if msc > last_msc:
                    last_msc, dup, seen_at_last = msc, 1, 1
                else:
                    dup += 1
            state[:] = [last_msc, dup]

    async def _request_quote_ticks(self, request: RequestQuoteTicks) -> None:
        inst = self._instrument(request.instrument_id)
        now = self._clock.timestamp_ns()
        end_ns = pd.Timestamp(request.end).value if request.end is not None else now
        start_ns = pd.Timestamp(request.start).value if request.start is not None else end_ns - 3600 * _NS
        ticks = await self._gw.call("copy_ticks_range", inst.raw_symbol.value,
                                    self._time.to_server_secs(start_ns), self._time.to_server_secs(end_ns) + 1,
                                    self._gw.mt5.COPY_TICKS_INFO)
        if ticks is None:
            self._log.warning(f"copy_ticks_range failed: {await self._gw.last_error()}")
            ticks = []
        size = self._quote_size(inst)
        quotes = [self._to_quote(inst, size, t, None) for t in ticks if t["bid"] > 0 and t["ask"] > 0]
        quotes = [q for q in quotes if start_ns <= q.ts_event <= end_ns]
        if request.limit and request.limit > 0:
            quotes = quotes[-request.limit:]
        self._log.info(f"History {request.instrument_id} quotes: {len(quotes)}")
        self._handle_quote_ticks(request.instrument_id, quotes, request.id, request.start, request.end,
                                 request.params)

    # ── instruments ──────────────────────────────────────────────────────────
    async def _subscribe_instruments(self, command: SubscribeInstruments) -> None:
        pass    # static specs, sent on connect

    async def _subscribe_instrument(self, command: SubscribeInstrument) -> None:
        pass

    async def _unsubscribe_instruments(self, command: UnsubscribeInstruments) -> None:
        pass

    async def _unsubscribe_instrument(self, command: UnsubscribeInstrument) -> None:
        pass

    async def _request_instrument(self, request: RequestInstrument) -> None:
        inst = await self._instrument_provider.load_symbol(request.instrument_id.symbol.value)
        self._handle_instrument(inst, request.id, request.start, request.end, request.params)
