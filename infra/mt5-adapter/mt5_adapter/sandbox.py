"""Paper trading on MT5 data: Nautilus simulates the venue, MT5 only feeds prices.

Pair the MT5 data client with the sandbox execution client below:

    data_clients={"MT5": MT5DataClientConfig(...)},
    exec_clients={"MT5": sandbox_exec_config(100_000, "USD", 100)},
    node.add_exec_client_factory("MT5", MT5SandboxExecClientFactory)

The sandbox matches orders against every MT5 quote (bid/ask) of the
instruments, so the strategy must subscribe to quote ticks. It does not match
on bars (a limit at a bar's close would fill instantly on the bar's own close).
Its state lives in memory: a restart starts flat again with the starting balance.

Why a subclass of Nautilus' SandboxExecutionClient: its simulated exchange
handles a bracket's SL/TP ("OTO children") by reading the entry's status from
the node's cache, but in a live node order events reach the cache
asynchronously. Children sent right behind the entry see it SUBMITTED and are
treated as stand-alone reduce-only orders (rejected); children already waiting
see it still ACCEPTED when it fills, and are never released. So this client
keeps the children to itself and submits them once the entry's OrderFilled
has been applied (cache updated); if the entry dies unfilled, they are
cancelled with it. The exchange's OUO handling of the SL/TP pair reads the
same stale cache, so the pair is also closed here: when one leg fills, the
other is cancelled (what MT5 does server-side).
"""
from __future__ import annotations

import time
from collections import deque
from decimal import Decimal

from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
from nautilus_trader.adapters.sandbox.execution import SandboxExecutionClient
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.messages import CancelOrder, SubmitOrder, SubmitOrderList
from nautilus_trader.live.factories import LiveExecClientFactory
from nautilus_trader.model.enums import ContingencyType, OrderStatus

from .common import VENUE

__all__ = ["sandbox_exec_config", "MT5SandboxExecutionClient", "MT5SandboxExecClientFactory"]

_MAX_HOLD_SECS = 5.0


def sandbox_exec_config(balance: float, currency: str = "USD", leverage: int = 100) -> SandboxExecutionClientConfig:
    return SandboxExecutionClientConfig(
        venue=VENUE.value,
        starting_balances=[f"{balance} {currency}"],
        base_currency=currency,
        oms_type="HEDGING",               # one position per bracket, like an MT5 hedging account
        account_type="MARGIN",
        default_leverage=Decimal(leverage),
        bar_execution=False,              # fill on quotes only
        reject_stop_orders=False,         # a stop already through the market triggers, as on MT5
    )


class MT5SandboxExecutionClient(SandboxExecutionClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._held: dict = {}            # entry ClientOrderId -> (command, children)
        self._legs: dict = {}            # working SL/TP leg -> its sibling legs
        self._backlog: deque = deque()   # market data held back while children are due
        self._drain_scheduled = False
        self._blocked_since: float | None = None
        self._msgbus.subscribe("events.order.*", handler=self._on_order_event)

    # Market data arrives in bursts (a poll's worth of ticks). If an entry fills
    # on one tick, its SL/TP must be working before the next tick is matched,
    # but they can only be sent once the fill has reached the cache. Until then
    # further data is queued and replayed afterwards.
    def on_data(self, data) -> None:
        if self._backlog or self._children_due():
            self._backlog.append(data)
            self._schedule_drain()
            return
        super().on_data(data)

    def _children_due(self) -> bool:
        """An entry has left the simulated book but the cache doesn't know yet."""
        for coid in self._held:
            order = self._cache.order(coid)
            engine = self.exchange.get_matching_engine(order.instrument_id)
            if engine is not None and not order.is_closed and not engine.order_exists(coid):
                return True
        return False

    def _schedule_drain(self) -> None:
        if not self._drain_scheduled:
            self._drain_scheduled = True
            self._loop.call_later(0.0005, self._drain)

    def _drain(self) -> None:
        self._drain_scheduled = False
        now = time.monotonic()
        if self._children_due():
            self._blocked_since = self._blocked_since or now
            if now - self._blocked_since < _MAX_HOLD_SECS:
                self._schedule_drain()
                return
            self._log.error(f"Order events stalled for {_MAX_HOLD_SECS}s; releasing held market data")
        self._blocked_since = None
        while self._backlog and not self._children_due():
            super().on_data(self._backlog.popleft())
        if self._backlog:
            self._schedule_drain()

    def submit_order_list(self, command: SubmitOrderList) -> None:
        orders = command.order_list.orders
        parent = orders[0]
        children = [o for o in orders[1:] if o.parent_order_id == parent.client_order_id]
        if parent.contingency_type != ContingencyType.OTO or not children:
            return super().submit_order_list(command)
        self._held[parent.client_order_id] = (command, children)
        self._client.submit_order(self._single(command, parent))

    def _on_order_event(self, event) -> None:
        siblings = self._legs.get(event.client_order_id)
        if siblings is not None:
            leg = self._cache.order(event.client_order_id)
            if leg.status == OrderStatus.FILLED:
                for coid in self._legs.pop(event.client_order_id):
                    self._legs.pop(coid, None)
                    other = self._cache.order(coid)
                    if other is not None and not other.is_closed:
                        self._client.cancel_order(CancelOrder(
                            trader_id=other.trader_id, strategy_id=other.strategy_id,
                            instrument_id=other.instrument_id, client_order_id=coid,
                            venue_order_id=other.venue_order_id, command_id=UUID4(),
                            ts_init=self._clock.timestamp_ns()))
            elif leg.is_closed:
                self._legs.pop(event.client_order_id, None)
            return
        held = self._held.get(event.client_order_id)
        if held is None:
            return
        parent = self._cache.order(event.client_order_id)
        command, children = held
        if parent.status == OrderStatus.FILLED:
            del self._held[event.client_order_id]
            for child in children:
                self._legs[child.client_order_id] = [c.client_order_id for c in children if c is not child]
                self._client.submit_order(self._single(command, child))
            if self._backlog:
                self._schedule_drain()
        elif parent.is_closed:                   # cancelled / rejected / expired unfilled
            del self._held[event.client_order_id]
            now = self._clock.timestamp_ns()
            for child in children:
                self._client.generate_order_submitted(child.strategy_id, child.instrument_id,
                                                      child.client_order_id, now)
                self.generate_order_canceled(child.strategy_id, child.instrument_id,
                                             child.client_order_id, None, now)

    def _single(self, command: SubmitOrderList, order) -> SubmitOrder:
        return SubmitOrder(trader_id=command.trader_id, strategy_id=command.strategy_id, order=order,
                           command_id=UUID4(), ts_init=self._clock.timestamp_ns(),
                           position_id=command.position_id, client_id=command.client_id)


class MT5SandboxExecClientFactory(LiveExecClientFactory):
    @staticmethod
    def create(loop, name: str, config: SandboxExecutionClientConfig, msgbus, cache, clock, portfolio=None):
        return MT5SandboxExecutionClient(loop=loop, clock=clock, portfolio=portfolio, msgbus=msgbus,
                                         cache=cache, config=config)


# TradingNode's builder hands the portfolio (which the simulated exchange needs)
# only to a factory of exactly this name
MT5SandboxExecClientFactory.__name__ = "SandboxLiveExecClientFactory"
