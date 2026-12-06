import asyncio
from decimal import Decimal

from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import LiveClock, MessageBus
from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.execution.messages import (
    CancelOrder,
    GenerateFillReports,
    GenerateOrderStatusReports,
    GeneratePositionStatusReports,
    SubmitOrder,
    SubmitOrderList,
)
from nautilus_trader.execution.reports import FillReport, OrderStatusReport, PositionStatusReport
from nautilus_trader.live.execution_client import LiveExecutionClient
from nautilus_trader.model.enums import (
    AccountType,
    LiquiditySide,
    OmsType,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionSide,
    TimeInForce,
)
from nautilus_trader.model.events.account import AccountState
from nautilus_trader.model.identifiers import (
    AccountId,
    ClientId,
    InstrumentId,
    PositionId,
    Symbol,
    TradeId,
    Venue,
    VenueOrderId,
)
from nautilus_trader.model.objects import AccountBalance, Currency, Money, Price, Quantity
from nautilus_trader.model.orders import (
    LimitOrder,
    MarketOrder,
    StopMarketOrder,
)

from algotrading_platform.adapters.mt5.client import MT5Client


class MT5ExecutionClient(LiveExecutionClient):
    """
    Execution client for MetaTrader 5 (Docker-compatible).
    Implements all the methods needed to sync account state,
    positions and orders.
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
        oms_type: OmsType = OmsType.HEDGING,
        account_type: AccountType = AccountType.MARGIN,
        base_currency: Currency | None = None,
    ):
        super().__init__(
            loop=loop,
            client_id=client_id,
            venue=venue,
            oms_type=oms_type,
            account_type=account_type,
            base_currency=base_currency,
            instrument_provider=instrument_provider,
            msgbus=msgbus,
            cache=cache,
            clock=clock,
        )
        self._mt5 = mt5_client
        self._client_order_id_map: dict[str, int] = {} # ClientOrderId -> MT5 Ticket

    async def _connect(self):
        if not self._mt5.connected:
            if not self._mt5.connect():
                raise ConnectionError("Failed to connect to the MT5 terminal (Docker)")

        account_info = self._mt5.get_account_info()
        if account_info:
            # The account prefix must match the client's "issuer" in Nautilus
            issuer = self.id.value.split('-')[0]
            account_id = AccountId(f"{issuer}-{account_info.login}")
            self._set_account_id(account_id)
            # Generate the account state for Nautilus
            from nautilus_trader.core.uuid import UUID4
            from nautilus_trader.model.enums import AccountType
            from nautilus_trader.model.events.account import AccountState
            from nautilus_trader.model.objects import AccountBalance, Money

            currency = Currency.from_str(account_info.currency)
            balance = Money(account_info.balance, currency)
            zero_money = Money(0, currency)

            _state = AccountState(  # noqa: F841 — constructed for parity; not yet dispatched (MT5 frozen)
                account_id,
                AccountType.MARGIN,
                currency,
                True,  # reported
                [AccountBalance(balance, zero_money, balance)],
                [],  # margins
                {},  # info
                UUID4(),
                self._clock.timestamp_ns(),
                self._clock.timestamp_ns(),
            )








            self._log.info(f"MT5 execution client connected. Account: {account_info.login}, Balance: {balance}")

    async def _disconnect(self):
        self._mt5.disconnect()
        self._log.info("MT5 execution client disconnected")

    async def _submit_order(self, command: SubmitOrder):
        order = command.order
        self._log.info(f"Received submit order command: {order.client_order_id}")
        symbol_str = order.instrument_id.symbol.value
        instrument = self._instrument_provider.find(order.instrument_id)
        if not instrument:
            self._log.error(f"Instrument {order.instrument_id} not found in the provider")
            return

        # Volume conversion: Nautilus (units) -> MT5 (lots)
        volume = float(order.quantity) / float(instrument.lot_size)

        api = self._mt5.api

        side = order.side
        if side == OrderSide.BUY:
            mt5_type = api.ORDER_TYPE_BUY if isinstance(order, MarketOrder) else \
                       api.ORDER_TYPE_BUY_LIMIT if isinstance(order, LimitOrder) else \
                       api.ORDER_TYPE_BUY_STOP
        else:
            mt5_type = api.ORDER_TYPE_SELL if isinstance(order, MarketOrder) else \
                       api.ORDER_TYPE_SELL_LIMIT if isinstance(order, LimitOrder) else \
                       api.ORDER_TYPE_SELL_STOP

        # SL/TP from tags or the temporary dict _pending_sl_tp
        sl = None
        tp = None

        # Check the temporary dict (filled from _submit_order_list)
        if hasattr(self, "_pending_sl_tp"):
            sl_tp = self._pending_sl_tp.get(str(order.client_order_id))
            if sl_tp:
                sl, tp = sl_tp

        # If not in the dict, check the tags
        if order.tags and sl is None and tp is None:
            for tag in order.tags:
                if tag.name.lower() == "sl":
                    sl = float(tag.value)
                elif tag.name.lower() == "tp":
                    tp = float(tag.value)


        info = self._mt5.get_symbol_info(symbol_str)
        if not info:
            self._log.error(f"Failed to get symbol spec for {symbol_str} to submit the order")
            return

        # Determine the supported filling type
        # In MT5: SYMBOL_FILLING_FOK = 1, SYMBOL_FILLING_IOC = 2
        filling_mode = getattr(info, "filling_mode", 0)
        if filling_mode & 1:
            type_filling = api.ORDER_FILLING_FOK
        elif filling_mode & 2:
            type_filling = api.ORDER_FILLING_IOC
        else:
            type_filling = api.ORDER_FILLING_RETURN

        # For market deals (TRADE_ACTION_DEAL) the current price (bid/ask) must be specified
        if isinstance(order, MarketOrder):
            tick = self._mt5.get_tick(symbol_str)
            if tick is None:
                self._log.error(f"Failed to get quotes for {symbol_str} before sending the market order")
                return
            price = tick.ask if side == OrderSide.BUY else tick.bid
        else:
            price = float(order.price) if hasattr(order, 'price') else \
                    float(order.stop_price) if hasattr(order, 'stop_price') else 0.0

        # Build the request for MT5
        request = {
            "action": api.TRADE_ACTION_DEAL if isinstance(order, MarketOrder) else api.TRADE_ACTION_PENDING,
            "symbol": str(instrument.raw_symbol),
            "volume": volume,
            "type": mt5_type,
            "price": price,
            "deviation": 10,
            "magic": 123456,
            "comment": str(order.client_order_id),
            "type_time": api.ORDER_TIME_GTC,
            "type_filling": type_filling,
        }

        if sl:
            request["sl"] = sl
        if tp:
            request["tp"] = tp

        self._log.info(f"Sending {type(order).__name__} to MT5: {instrument.raw_symbol} {volume} lots")
        self._log.debug(f"MT5 request: {request}")

        try:
            result = self._mt5.place_order(request)
        except Exception as e:
            self._log.error(f"Exception while sending order to MT5: {e}")
            result = None

        if result is None:
            reason = "MT5 error: No response from terminal (order_send returned None)"
            self._log.error(reason)
            self.generate_order_rejected(
                strategy_id=order.strategy_id,
                instrument_id=order.instrument_id,
                client_order_id=order.client_order_id,
                reason=reason,
                ts_event=self._clock.timestamp_ns(),
            )
            return
        elif result.retcode not in [api.TRADE_RETCODE_DONE, api.TRADE_RETCODE_PLACED]:
            reason = f"MT5 error: {result.comment} (code {result.retcode})"
            self.generate_order_rejected(
                strategy_id=order.strategy_id,
                instrument_id=order.instrument_id,
                client_order_id=order.client_order_id,
                reason=reason,
                ts_event=self._clock.timestamp_ns(),
            )
            return

        # Successful acceptance
        self._client_order_id_map[str(order.client_order_id)] = result.order

        self.generate_order_accepted(
            strategy_id=order.strategy_id,
            instrument_id=order.instrument_id,
            client_order_id=order.client_order_id,
            venue_order_id=VenueOrderId(str(result.order)),
            ts_event=self._clock.timestamp_ns(),
        )

        if isinstance(order, MarketOrder):
            self.generate_order_filled(
                strategy_id=order.strategy_id,
                instrument_id=order.instrument_id,
                client_order_id=order.client_order_id,
                venue_order_id=VenueOrderId(str(result.order)),
                venue_position_id=None,
                trade_id=TradeId(str(result.deal)),
                order_side=order.side,
                order_type=order.order_type,
                last_qty=order.quantity,
                last_px=Price(result.price, instrument.price_precision),
                quote_currency=instrument.quote_currency,
                commission=Money(0, instrument.quote_currency),
                liquidity_side=LiquiditySide.NO_LIQUIDITY_SIDE,
                ts_event=self._clock.timestamp_ns(),
            )

    async def _submit_order_list(self, command: SubmitOrderList):
        """
        Intercepts bracket orders (OrderList) from Nautilus.
        Instead of sending them as separate independent orders,
        we "collapse" them into one MT5 request with SL and TP parameters.
        """
        order_list = command.order_list
        primary_order = order_list.orders[0]

        # Look for StopLoss and TakeProfit among the linked orders
        sl = None
        tp = None
        for child in order_list.orders[1:]:
            if isinstance(child, StopMarketOrder) or (hasattr(child, 'trigger_price') and child.trigger_price):
                sl = float(child.trigger_price)
            elif isinstance(child, LimitOrder) or (hasattr(child, 'price') and child.price):
                tp = float(child.price)

        # primary_order.tags can't be changed (they are immutable in Cython).
        # Store SL/TP in a temporary dict so _submit_order picks them up.
        if not hasattr(self, "_pending_sl_tp"):
            self._pending_sl_tp = {}

        if sl is not None or tp is not None:
            self._pending_sl_tp[str(primary_order.client_order_id)] = (sl, tp)

        # Send the primary order to MT5
        from nautilus_trader.execution.messages import SubmitOrder
        submit_primary = SubmitOrder(
            trader_id=command.trader_id,
            strategy_id=primary_order.strategy_id,
            order=primary_order,
            command_id=command.id,
            ts_init=command.ts_init,
        )
        await self._submit_order(submit_primary)

        # Clear the temporary dict
        if hasattr(self, "_pending_sl_tp"):
            self._pending_sl_tp.pop(str(primary_order.client_order_id), None)

        # Generate ACCEPTED for the child orders,
        # since MT5 has taken over SL/TP execution.
        from nautilus_trader.model.identifiers import VenueOrderId
        for child in order_list.orders[1:]:
            self.generate_order_accepted(
                strategy_id=child.strategy_id,
                instrument_id=child.instrument_id,
                client_order_id=child.client_order_id,
                venue_order_id=VenueOrderId(str(primary_order.client_order_id) + "_child"),
                ts_event=self._clock.timestamp_ns(),
            )



    async def _cancel_order(self, cancellation: CancelOrder):
        self._log.info(f"Received cancel order command: {cancellation.client_order_id}")
        api = self._mt5.api
        ticket = self._client_order_id_map.get(str(cancellation.client_order_id))

        if not ticket:
            orders = self._mt5.get_orders()
            for o in orders:
                # Since the MT5 comment is truncated to 28 characters, use startswith for matching
                if o.comment and str(cancellation.client_order_id).startswith(o.comment):
                    ticket = o.ticket
                    break

        if ticket:
            request = {
                "action": api.TRADE_ACTION_REMOVE,
                "order": ticket,
            }
            result = self._mt5.place_order(request)
            if result and result.retcode == api.TRADE_RETCODE_DONE:
                self.generate_order_canceled(
                    strategy_id=cancellation.strategy_id,
                    instrument_id=cancellation.instrument_id,
                    client_order_id=cancellation.client_order_id,
                    venue_order_id=VenueOrderId(str(ticket)),
                    ts_event=self._clock.timestamp_ns(),
                )
            else:
                self._log.error(f"Failed to cancel MT5 order {ticket}")
        else:
            self._log.error(f"MT5 ticket not found for ClientOrderId {cancellation.client_order_id}")

    async def generate_account_state(self, account_id: AccountId) -> AccountState | None:
        """Sync balance and margin from MT5."""
        info = self._mt5.get_account_info()
        if not info:
            return None

        from nautilus_trader.model import currencies
        try:
            currency = getattr(currencies, info.currency)
        except AttributeError:
            currency = currencies.USD

        balance = AccountBalance(
            total=Money(info.equity, currency),
            locked=Money(info.margin, currency),
            free=Money(info.margin_free, currency),
        )

        return AccountState(
            account_id,
            self.account_type,
            currency,
            True,  # reported
            [balance],
            [],    # margins
            {},    # info
            UUID4(),
            self._clock.timestamp_ns(),
            self._clock.timestamp_ns(),
        )

    async def generate_order_status_reports(self, command: GenerateOrderStatusReports) -> list[OrderStatusReport]:
        """Sync active pending orders."""
        mt5_orders = self._mt5.get_orders()
        reports = []
        api = self._mt5.api

        for o in mt5_orders:
            instrument_id = InstrumentId(Symbol(o.symbol), self.venue)
            instrument = self._instrument_provider.find(instrument_id)
            if not instrument:
                continue

            reports.append(OrderStatusReport(
                account_id=self.account_id,
                instrument_id=instrument_id,
                venue_order_id=VenueOrderId(str(o.ticket)),
                order_side=OrderSide.BUY if o.type in [api.ORDER_TYPE_BUY_LIMIT, api.ORDER_TYPE_BUY_STOP] else OrderSide.SELL,
                order_type=OrderType.LIMIT,
                time_in_force=TimeInForce.GTC,
                order_status=OrderStatus.ACCEPTED,
                quantity=Quantity.from_str(str(o.volume_initial)),
                filled_qty=Quantity.from_str(str(o.volume_initial - o.volume_current)),
                report_id=UUID4(),
                ts_accepted=self._clock.timestamp_ns(),
                ts_last=self._clock.timestamp_ns(),
                ts_init=self._clock.timestamp_ns(),
            ))
        return reports

    async def generate_position_status_reports(self, command: GeneratePositionStatusReports) -> list[PositionStatusReport]:
        """Sync current open positions."""
        mt5_positions = self._mt5.get_positions()
        reports = []
        api = self._mt5.api

        for pos in mt5_positions:
            instrument_id = InstrumentId(Symbol(pos.symbol), self.venue)
            instrument = self._instrument_provider.find(instrument_id)
            if not instrument:
                continue

            side = PositionSide.LONG if pos.type == api.POSITION_TYPE_BUY else PositionSide.SHORT
            quantity = Quantity.from_int(int(pos.volume * float(instrument.lot_size)))

            reports.append(PositionStatusReport(
                account_id=self.account_id,
                instrument_id=instrument_id,
                position_side=side,
                quantity=quantity,
                report_id=UUID4(),
                ts_last=self._clock.timestamp_ns(),
                ts_init=self._clock.timestamp_ns(),
                venue_position_id=PositionId(str(pos.ticket)),
                avg_px_open=Decimal(str(pos.price_open)),
            ))
        return reports

    async def generate_fill_reports(self, command: GenerateFillReports) -> list[FillReport]:
        """
        In MT5, deals can be fetched from history.
        For now we return an empty list, since live fills
        are handled immediately in submit_order for Market orders.
        """
        return []
