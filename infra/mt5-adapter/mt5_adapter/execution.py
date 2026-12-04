"""MT5 execution client (hedging accounts).

Order mapping
  MARKET               -> TRADE_ACTION_DEAL
  LIMIT / STOP_MARKET  -> pending BUY/SELL_LIMIT / _STOP; if the price is already
                          through the market (MT5 would reject it) it is sent as a
                          market deal instead -- the fill a resting order would get
  bracket (OTO entry + OUO SL/TP)
                       -> ONE MT5 order carrying server-side sl/tp. The SL/TP
                          children are virtual on the Nautilus side: accepted on
                          submit, filled when MT5 closes the position with reason
                          SL/TP (the sibling is then cancelled), cancelled/modified
                          by editing the position's (or pending entry's) sl/tp.
  reduce-only / position_id -> DEAL with `position` = the MT5 position ticket.

Events come from polling: new deals of our magic (history_deals_get) drive
fills, vanished pending orders drive cancels/expiries. Every order carries
`magic`; the client order id is written into the MT5 comment (<= 31 chars) so
open orders can be matched after a restart. Venue position id = MT5 position
ticket, so Nautilus runs OmsType.HEDGING with one position per MT5 position.

Fills MT5 makes on its own for orders this process does not know (a position
reconciled after a restart hitting its server-side SL/TP, a manual close in the
terminal) are sent as FILLED OrderStatusReports, which Nautilus books as
external orders so its positions stay in step with the terminal.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.messages import (
    BatchCancelOrders, CancelAllOrders, CancelOrder, GenerateFillReports, GenerateOrderStatusReport,
    GenerateOrderStatusReports, GeneratePositionStatusReports, ModifyOrder, SubmitOrder, SubmitOrderList,
)
from nautilus_trader.execution.reports import FillReport, OrderStatusReport, PositionStatusReport
from nautilus_trader.live.execution_client import LiveExecutionClient
from nautilus_trader.model.enums import (
    AccountType, ContingencyType, LiquiditySide, OmsType, OrderSide, OrderStatus, OrderType,
    PositionSide, TimeInForce,
)
from nautilus_trader.model.identifiers import (
    AccountId, ClientId, ClientOrderId, PositionId, TradeId, VenueOrderId,
)
from nautilus_trader.model.objects import AccountBalance, Currency, MarginBalance, Money

from .common import VENUE, ServerTime, instrument_id
from .config import MT5ExecClientConfig
from .gateway import MT5Gateway
from .providers import MT5InstrumentProvider

_OK = (10008, 10009, 10010)          # PLACED, DONE, DONE_PARTIAL
_REPRICE = (10004, 10020, 10021)     # REQUOTE, PRICE_CHANGED, PRICE_OFF
_INVALID_FILL = 10030
_COMMENT_MAX = 31


@dataclass
class _Bracket:
    entry_id: ClientOrderId
    sl_id: ClientOrderId | None
    tp_id: ClientOrderId | None
    sl: float
    tp: float
    entry_ticket: int | None = None
    position_ticket: int | None = None
    open_children: set = field(default_factory=set)


@dataclass
class _Pending:                       # a pending MT5 order we placed and wait on
    ticket: int
    client_order_id: ClientOrderId | None
    instrument_id: object
    bracket: _Bracket | None = None
    misses: int = 0                   # polls it was gone without a known final state


class MT5ExecutionClient(LiveExecutionClient):
    def __init__(self, loop, gateway: MT5Gateway, msgbus, cache, clock,
                 instrument_provider: MT5InstrumentProvider, config: MT5ExecClientConfig,
                 name: str | None = None):
        super().__init__(loop=loop, client_id=ClientId(name or "MT5"), venue=VENUE,
                         oms_type=OmsType.HEDGING, account_type=AccountType.MARGIN,
                         base_currency=None, instrument_provider=instrument_provider,
                         msgbus=msgbus, cache=cache, clock=clock, config=config)
        self._gw = gateway
        self._cfg = config
        self._time = ServerTime(config.server_timezone)
        self._lock = asyncio.Lock()
        self._pending: dict[int, _Pending] = {}               # MT5 order ticket -> pending
        self._brackets: dict[ClientOrderId, _Bracket] = {}    # entry / sl / tp id -> bracket
        self._by_position: dict[int, _Bracket] = {}           # position ticket -> bracket
        self._seen_deals: set[int] = set()
        self._ccy: Currency | None = None
        self._poll_task = None
        self._last_account_ns = 0

    @property
    def mt5(self):
        return self._gw.mt5

    # ── connection ───────────────────────────────────────────────────────────
    async def _connect(self) -> None:
        await self._gw.connect()
        ai = await self._gw.call("account_info")
        if ai is None:
            raise RuntimeError(f"MT5 account_info unavailable: {await self._gw.last_error()}")
        if ai.trade_mode == self.mt5.ACCOUNT_TRADE_MODE_REAL and not self._cfg.allow_real:
            raise RuntimeError(f"MT5 account {ai.login} is REAL; set allow_real=True to trade it")
        if ai.margin_mode != self.mt5.ACCOUNT_MARGIN_MODE_RETAIL_HEDGING:
            raise RuntimeError(f"MT5 account {ai.login} is not a hedging account (margin_mode={ai.margin_mode})")
        self._set_account_id(AccountId(f"MT5-{ai.login}"))
        self._ccy = Currency.from_str(ai.currency)
        await self._instrument_provider.initialize()
        self._publish_account(ai)
        await self._await_account_registered()

        # history before now is reconciled via reports, not replayed as events
        for d in await self._deals():
            self._seen_deals.add(d.ticket)
        # our pending orders left from a previous run: watch them again
        for o in await self._gw.call("orders_get") or ():
            if o.magic == self._cfg.magic:
                self._pending[o.ticket] = _Pending(o.ticket, self._coid_from_comment(o.comment),
                                                   instrument_id(o.symbol))
        mode = {0: "DEMO", 1: "CONTEST", 2: "REAL"}.get(ai.trade_mode, ai.trade_mode)
        self._log.info(f"Connected to {ai.server} account {ai.login} ({mode}, {ai.currency}, "
                       f"balance {ai.balance}); {len(self._pending)} pending orders of magic {self._cfg.magic}")
        self._poll_task = self.create_task(self._poll_loop(), log_msg="mt5 exec poll")

    async def _disconnect(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            self._poll_task = None
        await self._gw.disconnect()

    # ── helpers ──────────────────────────────────────────────────────────────
    def _instrument(self, iid):
        inst = self._cache.instrument(iid)
        if inst is None:
            raise ValueError(f"instrument {iid} not in cache")
        return inst

    def _lots(self, iid, qty) -> float:
        cs = self._instrument_provider.contract_size[iid]
        step = self._instrument_provider.volume_step[iid]
        return round(round(float(qty) / cs / step) * step, 8)

    def _units(self, iid, lots: float):
        return self._instrument(iid).make_qty(lots * self._instrument_provider.contract_size[iid])

    @staticmethod
    def _coid_from_comment(comment: str) -> ClientOrderId | None:
        return ClientOrderId(comment) if comment and comment.startswith("O-") else None

    def _ts(self, server_msc: int) -> int:
        return self._time.to_utc_ns(server_msc / 1000)

    async def _deals(self):
        # MT5 compares these against server-wall times: span both the local clock
        # and the terminal's last tick, with a day's margin for any offset
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        tick = await self._gw.call("symbol_info_tick", self._cfg.symbols[0])
        server = datetime(1970, 1, 1) + timedelta(seconds=tick.time) if tick else now
        frm = min(now, server) - timedelta(hours=self._cfg.history_lookback_hours) - timedelta(days=1)
        deals = await self._gw.call("history_deals_get", frm, max(now, server) + timedelta(days=2))
        return [d for d in deals or () if d.magic == self._cfg.magic]

    def _filling(self, symbol_info) -> int:
        flags = symbol_info.filling_mode
        if flags & 1:
            return self.mt5.ORDER_FILLING_FOK
        if flags & 2:
            return self.mt5.ORDER_FILLING_IOC
        return self.mt5.ORDER_FILLING_RETURN

    def _publish_account(self, ai) -> None:
        total = Decimal(str(ai.balance))
        locked = min(max(Decimal(str(ai.margin)), Decimal(0)), total) if total > 0 else Decimal(0)
        balance = AccountBalance(Money(total, self._ccy), Money(locked, self._ccy), Money(total - locked, self._ccy))
        self.generate_account_state(balances=[balance], margins=[], reported=True,
                                    ts_event=self._clock.timestamp_ns(),
                                    info={"equity": ai.equity, "margin_free": ai.margin_free})
        self._last_account_ns = self._clock.timestamp_ns()

    async def _refresh_account(self) -> None:
        ai = await self._gw.call("account_info")
        if ai is not None:
            self._publish_account(ai)

    # ── order requests ───────────────────────────────────────────────────────
    async def _build_request(self, order, position_ticket: int | None = None,
                             sl: float = 0.0, tp: float = 0.0) -> dict:
        mt5 = self.mt5
        inst = self._instrument(order.instrument_id)
        symbol = inst.raw_symbol.value
        si = await self._gw.call("symbol_info", symbol)
        tick = await self._gw.call("symbol_info_tick", symbol)
        if si is None or tick is None:
            raise RuntimeError(f"no symbol info / tick for {symbol}: {await self._gw.last_error()}")
        buy = order.side == OrderSide.BUY
        req = {"symbol": symbol, "volume": self._lots(order.instrument_id, order.quantity),
               "magic": self._cfg.magic, "comment": order.client_order_id.value[:_COMMENT_MAX],
               "type_time": mt5.ORDER_TIME_GTC}
        if sl:
            req["sl"] = sl
        if tp:
            req["tp"] = tp
        market = order.order_type == OrderType.MARKET
        if order.order_type == OrderType.LIMIT:
            px = order.price.as_double()
            market = (buy and px >= tick.ask) or (not buy and px <= tick.bid)
            if not market:
                req.update(action=mt5.TRADE_ACTION_PENDING, price=px,
                           type=mt5.ORDER_TYPE_BUY_LIMIT if buy else mt5.ORDER_TYPE_SELL_LIMIT)
        elif order.order_type == OrderType.STOP_MARKET:
            px = order.trigger_price.as_double()
            market = (buy and px <= tick.ask) or (not buy and px >= tick.bid)
            if not market:
                req.update(action=mt5.TRADE_ACTION_PENDING, price=px,
                           type=mt5.ORDER_TYPE_BUY_STOP if buy else mt5.ORDER_TYPE_SELL_STOP)
        elif not market:
            raise ValueError(f"order type {order.order_type.name} not supported by the MT5 adapter")
        if market:
            if order.order_type != OrderType.MARKET:
                self._log.info(f"{order.client_order_id} {order.order_type.name} already through the "
                               f"market (bid {tick.bid} ask {tick.ask}) -> sent as market deal")
            req.update(action=mt5.TRADE_ACTION_DEAL, price=tick.ask if buy else tick.bid,
                       type=mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL,
                       deviation=self._cfg.deviation_points, type_filling=self._filling(si))
            if position_ticket is not None:
                req["position"] = position_ticket
        else:
            req["type_filling"] = mt5.ORDER_FILLING_RETURN
            if order.time_in_force == TimeInForce.DAY:
                req["type_time"] = mt5.ORDER_TIME_DAY
            elif order.time_in_force == TimeInForce.GTD and order.expire_time_ns:
                offset = self._time.utc_offset_secs(datetime.now(timezone.utc))
                req["type_time"] = mt5.ORDER_TIME_SPECIFIED
                req["expiration"] = int(order.expire_time_ns // 1_000_000_000) + offset
        return req

    async def _order_send(self, req: dict):
        """order_send; a market deal is re-priced after a requote and tries the
        other filling modes if the broker refuses the one chosen."""
        mt5 = self.mt5
        fillings = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
        tried_fill = {req.get("type_filling")}
        for attempt in range(4):
            res = await self._gw.call("order_send", req)
            if res is None:
                return None, f"order_send returned None: {await self._gw.last_error()}"
            if res.retcode in _OK:
                return res, None
            if req.get("action") != mt5.TRADE_ACTION_DEAL:
                break
            if res.retcode in _REPRICE:
                tick = await self._gw.call("symbol_info_tick", req["symbol"])
                if tick is None:
                    break
                req = {**req, "price": tick.ask if req["type"] == mt5.ORDER_TYPE_BUY else tick.bid}
                self._log.warning(f"retcode {res.retcode} ({res.comment}); retrying at {req['price']}")
                continue
            if res.retcode == _INVALID_FILL:
                nxt = next((f for f in fillings if f not in tried_fill), None)
                if nxt is None:
                    break
                tried_fill.add(nxt)
                req = {**req, "type_filling": nxt}
                self._log.warning(f"filling mode refused; retrying with type_filling={nxt}")
                continue
            break
        return None, f"retcode {res.retcode}: {res.comment}"

    async def _position_ticket_for(self, order, position_id) -> int | None:
        if position_id is not None:
            try:
                return int(position_id.value)
            except ValueError:
                pos = self._cache.position(position_id)
                if pos is not None and pos.venue_position_id is not None:
                    return int(pos.venue_position_id.value)
        if order.is_reduce_only:
            # hedging: an opposite deal without a ticket would open a new position
            want = self.mt5.POSITION_TYPE_SELL if order.side == OrderSide.BUY else self.mt5.POSITION_TYPE_BUY
            symbol = self._instrument(order.instrument_id).raw_symbol.value
            lots = self._lots(order.instrument_id, order.quantity)
            for p in await self._gw.call("positions_get", symbol=symbol) or ():
                if p.magic == self._cfg.magic and p.type == want and p.volume >= lots - 1e-9:
                    return p.ticket
            raise ValueError("reduce-only order but no matching MT5 position of our magic")
        return None

    async def _fill_from_result(self, order, res, venue_order_id, position_ticket: int | None,
                                liquidity=LiquiditySide.TAKER) -> int:
        """Book a market deal: from its history record (commission, position,
        time) when available, else from the order_send result. Returns the MT5
        position ticket."""
        self._seen_deals.add(res.deal)
        deal = await self._gw.call("history_deals_get", ticket=res.deal) if res.deal else None
        if deal:
            self._fill(order, deal[0], venue_order_id, liquidity)
            return deal[0].position_id
        inst = self._instrument(order.instrument_id)
        pos = position_ticket if position_ticket is not None else res.order   # hedging: new position = order ticket
        self.generate_order_filled(
            strategy_id=order.strategy_id, instrument_id=order.instrument_id,
            client_order_id=order.client_order_id, venue_order_id=venue_order_id,
            venue_position_id=PositionId(str(pos)), trade_id=TradeId(str(res.deal)),
            order_side=order.side, order_type=order.order_type,
            last_qty=self._units(order.instrument_id, res.volume), last_px=inst.make_price(res.price),
            quote_currency=inst.quote_currency, commission=Money(0, self._ccy or inst.quote_currency),
            liquidity_side=liquidity, ts_event=self._clock.timestamp_ns())
        return pos

    # ── commands ─────────────────────────────────────────────────────────────
    async def _submit_order(self, command: SubmitOrder) -> None:
        order = command.order
        async with self._lock:
            self.generate_order_submitted(order.strategy_id, order.instrument_id,
                                          order.client_order_id, self._clock.timestamp_ns())
            try:
                pos_ticket = await self._position_ticket_for(order, command.position_id)
                req = await self._build_request(order, pos_ticket)
            except Exception as e:
                self.generate_order_rejected(order.strategy_id, order.instrument_id,
                                             order.client_order_id, str(e), self._clock.timestamp_ns())
                return
            res, err = await self._order_send(req)
            if err:
                self.generate_order_rejected(order.strategy_id, order.instrument_id,
                                             order.client_order_id, err, self._clock.timestamp_ns())
                return
            vid = VenueOrderId(str(res.order))
            self.generate_order_accepted(order.strategy_id, order.instrument_id, order.client_order_id,
                                         vid, self._clock.timestamp_ns())
            if req["action"] == self.mt5.TRADE_ACTION_DEAL:
                await self._fill_from_result(order, res, vid, pos_ticket)
                if pos_ticket is not None:
                    await self._drop_legs_if_closed(pos_ticket)
            else:
                self._pending[res.order] = _Pending(res.order, order.client_order_id, order.instrument_id)

    async def _drop_legs_if_closed(self, pos_ticket: int) -> None:
        """A bracket position closed by our own deal: its SL/TP legs die with it."""
        br = self._by_position.get(pos_ticket)
        if br is None or await self._gw.call("positions_get", ticket=pos_ticket):
            return
        now = self._clock.timestamp_ns()
        for coid in sorted(br.open_children, key=str):
            o = self._cache.order(coid)
            if o is not None and not o.is_closed:
                self.generate_order_canceled(o.strategy_id, o.instrument_id, coid, o.venue_order_id, now)
        br.open_children.clear()
        self._by_position.pop(pos_ticket, None)

    async def _submit_order_list(self, command: SubmitOrderList) -> None:
        orders = command.order_list.orders
        entry = orders[0]
        children = orders[1:]
        is_bracket = (len(orders) == 3 and entry.contingency_type == ContingencyType.OTO
                      and all(c.parent_order_id == entry.client_order_id for c in children)
                      and sorted(c.order_type for c in children) == sorted([OrderType.STOP_MARKET, OrderType.LIMIT]))
        now = self._clock.timestamp_ns
        if not is_bracket:
            if any(o.contingency_type != ContingencyType.NO_CONTINGENCY for o in orders):
                for o in orders:
                    self.generate_order_submitted(o.strategy_id, o.instrument_id, o.client_order_id, now())
                    self.generate_order_rejected(o.strategy_id, o.instrument_id, o.client_order_id,
                                                 "MT5 adapter: only entry+SL+TP brackets are supported", now())
                return
            for o in orders:
                await self._submit_order(SubmitOrder(
                    trader_id=command.trader_id, strategy_id=command.strategy_id, order=o,
                    command_id=UUID4(), ts_init=now(), position_id=command.position_id))
            return

        sl_o = next(c for c in children if c.order_type == OrderType.STOP_MARKET)
        tp_o = next(c for c in children if c.order_type == OrderType.LIMIT)
        br = _Bracket(entry.client_order_id, sl_o.client_order_id, tp_o.client_order_id,
                      sl_o.trigger_price.as_double(), tp_o.price.as_double(),
                      open_children={sl_o.client_order_id, tp_o.client_order_id})
        async with self._lock:
            for o in orders:
                self.generate_order_submitted(o.strategy_id, o.instrument_id, o.client_order_id, now())
            try:
                req = await self._build_request(entry, None, sl=br.sl, tp=br.tp)
            except Exception as e:
                for o in orders:
                    self.generate_order_rejected(o.strategy_id, o.instrument_id, o.client_order_id, str(e), now())
                return
            res, err = await self._order_send(req)
            if err:
                for o in orders:
                    self.generate_order_rejected(o.strategy_id, o.instrument_id, o.client_order_id, err, now())
                return
            br.entry_ticket = res.order
            for o in orders:
                self._brackets[o.client_order_id] = br
            vid = VenueOrderId(str(res.order))
            self.generate_order_accepted(entry.strategy_id, entry.instrument_id, entry.client_order_id, vid, now())
            for c, tag in ((sl_o, "SL"), (tp_o, "TP")):
                self.generate_order_accepted(c.strategy_id, c.instrument_id, c.client_order_id,
                                             VenueOrderId(f"{res.order}-{tag}"), now())
            self._log.info(f"Bracket {entry.client_order_id}: MT5 order {res.order} "
                           f"{'filled at market' if req['action'] == self.mt5.TRADE_ACTION_DEAL else 'pending'} "
                           f"@ {req['price']} sl {br.sl} tp {br.tp} vol {req['volume']}")
            if req["action"] == self.mt5.TRADE_ACTION_DEAL:
                pos = await self._fill_from_result(entry, res, vid, None)
                br.position_ticket = pos
                self._by_position[pos] = br
            else:
                self._pending[res.order] = _Pending(res.order, entry.client_order_id, entry.instrument_id, br)

    async def _cancel_order(self, command: CancelOrder) -> None:
        async with self._lock:
            await self._cancel(command.client_order_id, command.strategy_id, command.instrument_id)

    async def _cancel(self, coid: ClientOrderId, strategy_id, iid) -> None:
        now = self._clock.timestamp_ns
        order = self._cache.order(coid)
        vid = order.venue_order_id if order else None
        br = self._brackets.get(coid)
        if br is not None and coid != br.entry_id:
            # an SL/TP leg: drop it from the position (or the pending entry)
            if coid not in br.open_children:
                self.generate_order_cancel_rejected(strategy_id, iid, coid, vid, "leg not open", now())
                return
            sl = 0.0 if coid == br.sl_id else br.sl
            tp = 0.0 if coid == br.tp_id else br.tp
            err = await self._set_sltp(br, sl, tp)
            if err:
                self.generate_order_cancel_rejected(strategy_id, iid, coid, vid, err, now())
                return
            br.sl, br.tp = sl, tp
            br.open_children.discard(coid)
            self.generate_order_canceled(strategy_id, iid, coid, vid, now())
            return
        ticket = next((t for t, p in self._pending.items() if p.client_order_id == coid), None)
        if ticket is None:
            self.generate_order_cancel_rejected(strategy_id, iid, coid, vid, "no pending MT5 order", now())
            return
        res, err = await self._order_send({"action": self.mt5.TRADE_ACTION_REMOVE, "order": ticket})
        if err:
            self.generate_order_cancel_rejected(strategy_id, iid, coid, vid, err, now())
            return
        p = self._pending.pop(ticket)
        self._closed_pending(p, "canceled")

    async def _set_sltp(self, br: _Bracket, sl: float, tp: float) -> str | None:
        mt5 = self.mt5
        if br.position_ticket is not None:
            pos = await self._gw.call("positions_get", ticket=br.position_ticket)
            if not pos:
                return f"position {br.position_ticket} not open"
            req = {"action": mt5.TRADE_ACTION_SLTP, "position": br.position_ticket,
                   "symbol": pos[0].symbol, "sl": sl, "tp": tp, "magic": self._cfg.magic}
        else:
            o = await self._gw.call("orders_get", ticket=br.entry_ticket)
            if not o:
                return f"order {br.entry_ticket} not pending"
            req = {"action": mt5.TRADE_ACTION_MODIFY, "order": br.entry_ticket, "price": o[0].price_open,
                   "sl": sl, "tp": tp, "type_time": o[0].type_time, "expiration": o[0].time_expiration}
        _, err = await self._order_send(req)
        return err

    async def _modify_order(self, command: ModifyOrder) -> None:
        now = self._clock.timestamp_ns
        coid = command.client_order_id
        order = self._cache.order(coid)
        async with self._lock:
            def reject(reason):
                self.generate_order_modify_rejected(command.strategy_id, command.instrument_id, coid,
                                                    order.venue_order_id if order else None, reason, now())
            if order is None:
                return reject("unknown order")
            if command.quantity is not None and command.quantity != order.quantity:
                return reject("MT5 adapter: quantity changes not supported")
            br = self._brackets.get(coid)
            if br is not None and coid != br.entry_id:
                if coid not in br.open_children:
                    return reject("leg not open")
                sl, tp = br.sl, br.tp
                if coid == br.sl_id and command.trigger_price is not None:
                    sl = command.trigger_price.as_double()
                if coid == br.tp_id and command.price is not None:
                    tp = command.price.as_double()
                err = await self._set_sltp(br, sl, tp)
                if err:
                    return reject(err)
                br.sl, br.tp = sl, tp
            else:
                ticket = next((t for t, p in self._pending.items() if p.client_order_id == coid), None)
                if ticket is None:
                    return reject("no pending MT5 order")
                o = await self._gw.call("orders_get", ticket=ticket)
                if not o:
                    return reject(f"order {ticket} not pending")
                o = o[0]
                px = command.price or command.trigger_price
                req = {"action": self.mt5.TRADE_ACTION_MODIFY, "order": ticket,
                       "price": px.as_double() if px is not None else o.price_open,
                       "sl": o.sl, "tp": o.tp, "type_time": o.type_time, "expiration": o.time_expiration}
                _, err = await self._order_send(req)
                if err:
                    return reject(err)
            self.generate_order_updated(command.strategy_id, command.instrument_id, coid, order.venue_order_id,
                                        order.quantity, command.price or getattr(order, "price", None),
                                        command.trigger_price or getattr(order, "trigger_price", None), now())

    async def _cancel_all_orders(self, command: CancelAllOrders) -> None:
        async with self._lock:
            for o in self._cache.orders_open(venue=VENUE, instrument_id=command.instrument_id,
                                             strategy_id=command.strategy_id, side=command.order_side):
                if not o.is_closed:     # a bracket's legs close with its entry
                    await self._cancel(o.client_order_id, o.strategy_id, o.instrument_id)

    async def _batch_cancel_orders(self, command: BatchCancelOrders) -> None:
        async with self._lock:
            for c in command.cancels:
                await self._cancel(c.client_order_id, c.strategy_id, c.instrument_id)

    # ── polling: fills, closes, cancels ──────────────────────────────────────
    async def _poll_loop(self) -> None:
        while True:
            try:
                async with self._lock:
                    await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log.error(f"exec poll: {e!r}")
            await asyncio.sleep(self._cfg.poll_secs)

    async def _poll_once(self) -> None:
        new = [d for d in await self._deals() if d.ticket not in self._seen_deals]
        new.sort(key=lambda d: (d.time_msc, d.ticket))
        for d in new:
            self._seen_deals.add(d.ticket)
            try:
                self._on_deal(d)
            except Exception as e:
                self._log.error(f"deal {d.ticket}: {e!r}")
        if self._pending:
            open_tickets = {o.ticket for o in await self._gw.call("orders_get") or ()}
            for ticket, p in list(self._pending.items()):
                if ticket in open_tickets:
                    continue
                hist = await self._gw.call("history_orders_get", ticket=ticket)
                state = hist[0].state if hist else None
                mt5 = self.mt5
                if state in (mt5.ORDER_STATE_FILLED, mt5.ORDER_STATE_PARTIAL):
                    p.misses += 1                    # its deal shows up on a later poll
                    if p.misses > 30:
                        self._log.error(f"MT5 order {ticket} filled but no deal seen; dropping")
                        self._pending.pop(ticket)
                    continue
                if state is None and p.misses < 5:
                    p.misses += 1                    # history may lag a moment
                    continue
                self._pending.pop(ticket)
                kind = {mt5.ORDER_STATE_EXPIRED: "expired", mt5.ORDER_STATE_REJECTED: "rejected"}.get(state, "canceled")
                self._closed_pending(p, kind)
        if new or self._clock.timestamp_ns() - self._last_account_ns > self._cfg.account_refresh_secs * 1e9:
            await self._refresh_account()

    def _closed_pending(self, p: _Pending, kind: str) -> None:
        now = self._clock.timestamp_ns()
        ids = [p.client_order_id] if p.client_order_id else []
        if p.bracket:
            ids += sorted(p.bracket.open_children, key=str)
            p.bracket.open_children.clear()
        for coid in ids:
            order = self._cache.order(coid)
            if order is None or order.is_closed:
                continue
            if kind == "expired":
                self.generate_order_expired(order.strategy_id, order.instrument_id, coid, order.venue_order_id, now)
            elif kind == "rejected":
                self.generate_order_rejected(order.strategy_id, order.instrument_id, coid, "rejected by MT5", now)
            else:
                self.generate_order_canceled(order.strategy_id, order.instrument_id, coid, order.venue_order_id, now)

    def _on_deal(self, d) -> None:
        mt5 = self.mt5
        iid = instrument_id(d.symbol)
        if d.entry == mt5.DEAL_ENTRY_IN:
            p = self._pending.pop(d.order, None)
            order = self._cache.order(p.client_order_id) if p and p.client_order_id else None
            if order is None:
                self._report_external(d)
                return
            self._fill(order, d, order.venue_order_id,
                       LiquiditySide.MAKER if order.order_type == OrderType.LIMIT else LiquiditySide.TAKER)
            if p.bracket:
                p.bracket.position_ticket = d.position_id
                self._by_position[d.position_id] = p.bracket
            return
        # closing deal (OUT / OUT_BY / INOUT)
        br = self._by_position.get(d.position_id)
        if br is not None and br.open_children:
            leg = br.tp_id if d.reason == mt5.DEAL_REASON_TP else br.sl_id
            if leg not in br.open_children:
                leg = next(iter(br.open_children))
            if d.reason not in (mt5.DEAL_REASON_SL, mt5.DEAL_REASON_TP):
                self._log.warning(f"position {d.position_id} closed by reason {d.reason} "
                                  f"(not SL/TP); booked on the {'TP' if leg == br.tp_id else 'SL'} leg")
            order = self._cache.order(leg)
            self._fill(order, d, order.venue_order_id,
                       LiquiditySide.MAKER if leg == br.tp_id else LiquiditySide.TAKER)
            br.open_children.discard(leg)
            if not self._position_open_after(d):
                now = self._clock.timestamp_ns()
                for other in list(br.open_children):
                    o = self._cache.order(other)
                    self.generate_order_canceled(o.strategy_id, o.instrument_id, other, o.venue_order_id, now)
                br.open_children.clear()
                self._by_position.pop(d.position_id, None)
            return
        if d.order in self._known_market_orders():
            return      # our own reduce-only deal, filled synchronously
        self._report_external(d)

    def _known_market_orders(self) -> set[int]:
        out = set()
        for o in self._cache.orders(venue=VENUE):
            if o.venue_order_id is not None and o.venue_order_id.value.isdigit():
                out.add(int(o.venue_order_id.value))
        return out

    def _position_open_after(self, d) -> bool:
        # a close deal of the full volume ends the position; SL/TP always close in full
        br = self._by_position.get(d.position_id)
        if br is None:
            return False
        entry = self._cache.order(br.entry_id)
        return entry is not None and self._lots(entry.instrument_id, entry.filled_qty) - d.volume > 1e-9

    def _fill(self, order, d, venue_order_id, liquidity) -> None:
        inst = self._instrument(order.instrument_id)
        cost = -(d.commission + d.fee)
        self.generate_order_filled(
            strategy_id=order.strategy_id, instrument_id=order.instrument_id,
            client_order_id=order.client_order_id, venue_order_id=venue_order_id,
            venue_position_id=PositionId(str(d.position_id)), trade_id=TradeId(str(d.ticket)),
            order_side=OrderSide.BUY if d.type == self.mt5.DEAL_TYPE_BUY else OrderSide.SELL,
            order_type=order.order_type,
            last_qty=self._units(order.instrument_id, d.volume), last_px=inst.make_price(d.price),
            quote_currency=inst.quote_currency, commission=Money(cost, self._ccy),
            liquidity_side=liquidity, ts_event=self._ts(d.time_msc),
            info={"mt5_deal": d.ticket, "mt5_reason": d.reason, "swap": d.swap, "profit": d.profit})

    def _report_external(self, d) -> None:
        """A fill of an order this process doesn't track: let Nautilus book it."""
        iid = instrument_id(d.symbol)
        inst = self._cache.instrument(iid)
        if inst is None:
            self._log.warning(f"deal {d.ticket} on unloaded symbol {d.symbol}; ignored")
            return
        qty = self._units(iid, d.volume)
        ts = self._ts(d.time_msc)
        side = OrderSide.BUY if d.type == self.mt5.DEAL_TYPE_BUY else OrderSide.SELL
        self._log.warning(f"external fill: deal {d.ticket} {side.name} {d.volume} lots {d.symbol} "
                          f"@ {d.price} position {d.position_id} reason {d.reason}")
        self._send_order_status_report(OrderStatusReport(
            account_id=self.account_id, instrument_id=iid, venue_order_id=VenueOrderId(str(d.order)),
            order_side=side, order_type=OrderType.MARKET, time_in_force=TimeInForce.GTC,
            order_status=OrderStatus.FILLED, quantity=qty, filled_qty=qty,
            avg_px=Decimal(str(d.price)), report_id=UUID4(), ts_accepted=ts, ts_last=ts,
            ts_init=self._clock.timestamp_ns(), venue_position_id=PositionId(str(d.position_id))))

    # ── reconciliation reports ───────────────────────────────────────────────
    def _order_report(self, o, status: OrderStatus, filled_lots: float = 0.0) -> OrderStatusReport | None:
        mt5 = self.mt5
        iid = instrument_id(o.symbol)
        inst = self._cache.instrument(iid)
        if inst is None:
            return None
        kinds = {mt5.ORDER_TYPE_BUY: (OrderSide.BUY, OrderType.MARKET),
                 mt5.ORDER_TYPE_SELL: (OrderSide.SELL, OrderType.MARKET),
                 mt5.ORDER_TYPE_BUY_LIMIT: (OrderSide.BUY, OrderType.LIMIT),
                 mt5.ORDER_TYPE_SELL_LIMIT: (OrderSide.SELL, OrderType.LIMIT),
                 mt5.ORDER_TYPE_BUY_STOP: (OrderSide.BUY, OrderType.STOP_MARKET),
                 mt5.ORDER_TYPE_SELL_STOP: (OrderSide.SELL, OrderType.STOP_MARKET)}
        if o.type not in kinds:
            return None
        side, otype = kinds[o.type]
        ts = self._ts(o.time_setup_msc)
        px = inst.make_price(o.price_open)
        return OrderStatusReport(
            account_id=self.account_id, instrument_id=iid, venue_order_id=VenueOrderId(str(o.ticket)),
            order_side=side, order_type=otype, time_in_force=TimeInForce.GTC, order_status=status,
            quantity=self._units(iid, o.volume_initial), filled_qty=self._units(iid, filled_lots),
            report_id=UUID4(), ts_accepted=ts, ts_last=ts, ts_init=self._clock.timestamp_ns(),
            client_order_id=self._coid_from_comment(o.comment),
            price=px if otype == OrderType.LIMIT else None,
            trigger_price=px if otype == OrderType.STOP_MARKET else None)

    async def generate_order_status_reports(self, command: GenerateOrderStatusReports) -> list[OrderStatusReport]:
        out = []
        for o in await self._gw.call("orders_get") or ():
            if o.magic != self._cfg.magic:
                continue
            r = self._order_report(o, OrderStatus.ACCEPTED)
            if r and (command.instrument_id is None or r.instrument_id == command.instrument_id):
                out.append(r)
        return out

    async def generate_order_status_report(self, command: GenerateOrderStatusReport) -> OrderStatusReport | None:
        ticket = None
        if command.venue_order_id is not None and command.venue_order_id.value.isdigit():
            ticket = int(command.venue_order_id.value)
        elif command.client_order_id is not None:
            ticket = next((t for t, p in self._pending.items() if p.client_order_id == command.client_order_id), None)
        if ticket is None:
            return None
        o = await self._gw.call("orders_get", ticket=ticket)
        if o:
            return self._order_report(o[0], OrderStatus.ACCEPTED)
        h = await self._gw.call("history_orders_get", ticket=ticket)
        if not h:
            return None
        mt5 = self.mt5
        status = {mt5.ORDER_STATE_FILLED: OrderStatus.FILLED, mt5.ORDER_STATE_PARTIAL: OrderStatus.PARTIALLY_FILLED,
                  mt5.ORDER_STATE_CANCELED: OrderStatus.CANCELED, mt5.ORDER_STATE_EXPIRED: OrderStatus.EXPIRED,
                  mt5.ORDER_STATE_REJECTED: OrderStatus.REJECTED}.get(h[0].state, OrderStatus.ACCEPTED)
        return self._order_report(h[0], status, h[0].volume_initial - h[0].volume_current)

    async def generate_fill_reports(self, command: GenerateFillReports) -> list[FillReport]:
        return []   # positions are reconciled from position reports

    async def generate_position_status_reports(self, command: GeneratePositionStatusReports) -> list[PositionStatusReport]:
        out = []
        for p in await self._gw.call("positions_get") or ():
            if p.magic != self._cfg.magic:
                continue
            iid = instrument_id(p.symbol)
            if self._cache.instrument(iid) is None:
                continue
            if command.instrument_id is not None and iid != command.instrument_id:
                continue
            out.append(PositionStatusReport(
                account_id=self.account_id, instrument_id=iid,
                position_side=PositionSide.LONG if p.type == self.mt5.POSITION_TYPE_BUY else PositionSide.SHORT,
                quantity=self._units(iid, p.volume), report_id=UUID4(),
                ts_last=self._ts(p.time_update_msc), ts_init=self._clock.timestamp_ns(),
                venue_position_id=PositionId(str(p.ticket)), avg_px_open=Decimal(str(p.price_open))))
        return out
