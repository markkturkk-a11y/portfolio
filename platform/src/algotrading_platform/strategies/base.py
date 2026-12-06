"""BaseFXStrategy: standardized FX strategy base for Nautilus Trader.

Provides reusable building blocks every strategy needs:
  - position sizing as % of equity (uses contract_size / leverage)
  - buy/sell with SL/TP in pips
  - daily-loss kill switch
  - close_all helper
  - unified trade logging hook (overridable)

Concrete strategies subclass this and implement on_start / on_bar / on_quote_tick
as usual; they call self.buy_with_sl_tp / self.sell_with_sl_tp instead of
constructing orders by hand.

We avoid hard-coding Nautilus imports at module load time so that pure-python
helpers in this file can be unit-tested without a full Nautilus install.
"""

from __future__ import annotations

import logging
import uuid as _uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.trading.strategy import Strategy

log = logging.getLogger(__name__)


class BaseFXConfig(StrategyConfig, frozen=True, kw_only=True):
    """Base config every FX strategy extends. Adds the fields BaseFXStrategy needs."""

    instrument_id: InstrumentId
    bar_type: str
    risk_pct: float = 1.0           # default risk per trade as % of equity
    max_daily_loss_pct: float = 5.0 # kill switch: -5% on the day → stop trading
    pip_size: float | None = None   # auto-derived from instrument if None
    recalc_interval_secs: int | None = None  # cron-like param recalc; None = disabled


class BaseFXStrategy(Strategy):
    """Common FX strategy plumbing.

    Subclasses MUST call ``super().__init__(config)`` and override the usual
    Nautilus event handlers (``on_start``, ``on_bar`` etc.).
    """

    def __init__(self, config: BaseFXConfig):
        super().__init__(config)
        # ``self.config`` is provided by Nautilus' Actor base (readonly).
        self._instrument: Any | None = None
        self._day_open_balance: float | None = None
        self._current_day: date | None = None
        self._kill_switch_tripped: bool = False

    # ----- lifecycle -------------------------------------------------------
    def on_start(self) -> None:  # pragma: no cover - to be overridden
        self._instrument = self.cache.instrument(self.config.instrument_id)
        if self._instrument is None:
            self.log.error(f"instrument not found: {self.config.instrument_id}")
        self._register_recalc_timer()

    # ----- periodic parameter recalculation --------------------------------
    #
    # Subclasses override ``recalc_params`` to recompute their own parameters
    # (e.g. risk sizing) on a fixed cadence. Set ``recalc_interval_secs`` in the
    # config to enable it. The timer uses Nautilus' clock, which is driven by
    # *data time* in backtest and *wall-clock time* in live — so one override
    # covers both modes with no extra plumbing.
    #
    # The callback runs on the engine thread. There is NO built-in throttling:
    # a heavy ``recalc_params`` will block bar/tick processing for its duration,
    # so keep it cheap, or offload heavy work yourself (e.g. submit to your own
    # executor and apply the result on the next call).
    RECALC_TIMER_NAME = "recalc_params"

    def _register_recalc_timer(self) -> None:
        interval = self.config.recalc_interval_secs
        if not interval or interval <= 0:
            return
        from datetime import timedelta as _timedelta

        self.clock.set_timer(
            name=self.RECALC_TIMER_NAME,
            interval=_timedelta(seconds=int(interval)),
            callback=self._on_recalc_timer,
        )
        self.log.info(f"recalc timer armed: every {interval}s")

    def _on_recalc_timer(self, event: Any) -> None:
        """Nautilus TimeEvent callback → dispatch to the user override."""
        try:
            self.recalc_params()
        except Exception as e:  # never let a recalc error kill the run
            self.log.error(f"recalc_params failed: {e}")

    def recalc_params(self) -> None:
        """Override to recompute strategy parameters on the configured cadence.

        Default is a no-op. Mutate your own attributes here (the strategy owns
        the cost of this call — see the throttling note above).
        """
        return None

    # ----- warmup hook -----------------------------------------------------
    def warmup_bars_required(self) -> int:
        """How many bars of the primary timeframe the strategy needs before it
        can produce reliable signals (typically the longest indicator period).

        The runner uses this when ``data.warmup_bars: auto`` is set in the YAML
        to extend the data load window backwards from ``data.start``. Override
        in subclasses to declare your true requirement; default 0 means "no
        warmup needed" (indicators will initialize during the live/backtest
        period itself).
        """
        return 0

    # ----- pip math --------------------------------------------------------
    @property
    def pip_size(self) -> float:
        if self.config.pip_size is not None:
            return self.config.pip_size
        if self._instrument is None:
            return 0.0001
        # JPY pairs: pip = 0.01, others = 0.0001
        sym = str(self.config.instrument_id.symbol)
        return 0.01 if "JPY" in sym else 0.0001

    def pips_to_price(self, pips: float) -> float:
        return pips * self.pip_size

    # ----- account helpers -------------------------------------------------
    def equity_usd(self) -> float:
        """Approx account equity in account currency. Uses portfolio.account."""
        try:
            account = self.portfolio.account(self.config.instrument_id.venue)
            if account is None:
                return 0.0
            balance = account.balance_total()
            return float(balance.as_double()) if balance else 0.0
        except Exception as e:
            self.log.warning(f"could not read account balance: {e}")
            return 0.0

    def daily_pnl_pct(self) -> float:
        if not self._day_open_balance:
            return 0.0
        eq = self.equity_usd()
        if not eq:
            return 0.0
        return ((eq - self._day_open_balance) / self._day_open_balance) * 100.0

    def _maybe_roll_day(self, ts_ns: int) -> None:
        from datetime import datetime

        d = datetime.fromtimestamp(ts_ns / 1e9, tz=UTC).date()
        if self._current_day != d:
            self._current_day = d
            self._day_open_balance = self.equity_usd() or self._day_open_balance
            self._kill_switch_tripped = False

    # ----- kill switch -----------------------------------------------------
    def kill_switch_active(self) -> bool:
        if self._kill_switch_tripped:
            return True
        if self.daily_pnl_pct() <= -abs(self.config.max_daily_loss_pct):
            self._kill_switch_tripped = True
            self.log.warning(
                f"kill switch tripped: daily P&L {self.daily_pnl_pct():.2f}% "
                f"<= -{self.config.max_daily_loss_pct}%"
            )
            self.close_all()
            return True
        return False

    # ----- order helpers ---------------------------------------------------
    def _is_crypto_instrument(self) -> bool:
        """Crypto instruments size in fractional base units (size_precision > 0);
        FX pairs size in whole units of 100k-unit lots."""
        inst = self._instrument
        return bool(inst is not None and getattr(inst, "size_precision", 0) > 0)

    def _qty_for_risk(self, sl_pips: float, risk_pct: float | None) -> Quantity:
        """Convert risk % of equity + SL distance to a position size.

        FX: sized in whole units (100k-unit lot math). Crypto: sized in
        fractional base units = risk_quote / sl_distance_price, rounded to the
        instrument's size precision.
        """
        if self._instrument is None:
            raise RuntimeError("instrument not loaded")
        risk_pct = risk_pct if risk_pct is not None else self.config.risk_pct
        equity = self.equity_usd()
        risk_quote = equity * (risk_pct / 100.0)

        if self._is_crypto_instrument():
            sl_distance = sl_pips * self.pip_size  # price units of risk per base unit
            if sl_distance <= 0 or risk_quote <= 0:
                return self._instrument.make_qty(float(self._instrument.min_quantity))
            base_units = risk_quote / sl_distance
            min_q = float(self._instrument.min_quantity) if self._instrument.min_quantity else 0.0
            base_units = max(min_q, base_units)
            return self._instrument.make_qty(base_units)

        # FX path: 1 standard lot = 100_000 units; pip value ≈ pip_size * 100_000.
        pip_value_per_lot = self.pip_size * 100_000
        if pip_value_per_lot <= 0 or sl_pips <= 0:
            return Quantity.from_str("1000")
        units = (risk_quote / (sl_pips * pip_value_per_lot)) * 100_000
        units = max(int(self._instrument.min_quantity.as_double()), int(units))
        return Quantity.from_int(units)

    def buy_with_sl_tp(
        self,
        sl_pips: float,
        tp_pips: float,
        *,
        risk_pct: float | None = None,
        reference_price: float | None = None,
    ) -> None:
        """Submit a market BUY with a stop and a take-profit attached as bracket."""
        if self.kill_switch_active():
            return
        ref = reference_price if reference_price is not None else self._best_ask()
        if ref is None:
            self.log.warning("no reference price for buy")
            return
        qty = self._qty_for_risk(sl_pips, risk_pct)
        sl = ref - self.pips_to_price(sl_pips)
        tp = ref + self.pips_to_price(tp_pips)
        self._submit_bracket(OrderSide.BUY, qty, sl, tp)

    def sell_with_sl_tp(
        self,
        sl_pips: float,
        tp_pips: float,
        *,
        risk_pct: float | None = None,
        reference_price: float | None = None,
    ) -> None:
        if self.kill_switch_active():
            return
        ref = reference_price if reference_price is not None else self._best_bid()
        if ref is None:
            self.log.warning("no reference price for sell")
            return
        qty = self._qty_for_risk(sl_pips, risk_pct)
        sl = ref + self.pips_to_price(sl_pips)
        tp = ref - self.pips_to_price(tp_pips)
        self._submit_bracket(OrderSide.SELL, qty, sl, tp)

    def buy_with_sl_tp_price(
        self,
        *,
        sl_price: float,
        tp_price: float,
        risk_pct: float | None = None,
        reference_price: float | None = None,
    ) -> None:
        """Submit a market BUY with explicit absolute SL/TP prices.

        Useful for breakout strategies where SL/TP come from market structure
        (for example swing levels) rather than fixed pips.
        Position size is sized so the stop-out costs ``risk_pct`` of equity.
        """
        if self.kill_switch_active():
            return
        ref = reference_price if reference_price is not None else self._best_ask()
        if ref is None:
            self.log.warning("no reference price for buy")
            return
        sl_dist = ref - sl_price
        if sl_dist <= 0:
            self.log.warning(f"buy_with_sl_tp_price: SL {sl_price} not below entry {ref}")
            return
        sl_pips = sl_dist / self.pip_size
        qty = self._qty_for_risk(sl_pips, risk_pct)
        self._submit_bracket(OrderSide.BUY, qty, sl_price, tp_price)

    def sell_with_sl_tp_price(
        self,
        *,
        sl_price: float,
        tp_price: float,
        risk_pct: float | None = None,
        reference_price: float | None = None,
    ) -> None:
        if self.kill_switch_active():
            return
        ref = reference_price if reference_price is not None else self._best_bid()
        if ref is None:
            self.log.warning("no reference price for sell")
            return
        sl_dist = sl_price - ref
        if sl_dist <= 0:
            self.log.warning(f"sell_with_sl_tp_price: SL {sl_price} not above entry {ref}")
            return
        sl_pips = sl_dist / self.pip_size
        qty = self._qty_for_risk(sl_pips, risk_pct)
        self._submit_bracket(OrderSide.SELL, qty, sl_price, tp_price)

    def close_all(self) -> None:
        for pos in self.cache.positions_open(instrument_id=self.config.instrument_id):
            self.close_position(pos)

    # ----- internals -------------------------------------------------------
    def _last_bar_close(self) -> float | None:
        """Fallback reference price for bar-only feeds (e.g. crypto klines) where
        no quote ticks exist in the cache."""
        try:
            bar_type = getattr(self.config, "bar_type", None)
            if not bar_type:
                return None
            from nautilus_trader.model.data import BarType

            bars = self.cache.bars(BarType.from_str(str(bar_type)))
            if bars:
                return float(bars[0].close)
        except Exception:
            return None
        return None

    def _best_bid(self) -> float | None:
        q = self.cache.quote_tick(self.config.instrument_id)
        if q is not None:
            return float(q.bid_price)
        return self._last_bar_close()

    def _best_ask(self) -> float | None:
        q = self.cache.quote_tick(self.config.instrument_id)
        if q is not None:
            return float(q.ask_price)
        return self._last_bar_close()

    def _submit_bracket(self, side: OrderSide, qty: Quantity, sl: float, tp: float) -> None:
        if self._instrument is None:
            return
        bracket = self.order_factory.bracket(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=qty,
            sl_trigger_price=Price(Decimal(str(sl)), self._instrument.price_precision),
            tp_price=Price(Decimal(str(tp)), self._instrument.price_precision),
            time_in_force=TimeInForce.GTC,
        )
        self.submit_order_list(bracket)

    # ----- event sink (live runtime: persistence + Redis publish) ----------
    def set_event_sink(self, sink, run_id, session_factory) -> None:
        """Attach an EventSink (Redis pub/sub) + DB for recording strategy events.

        Called by the runner before TradingNode.start().
        """
        self._event_sink = sink
        self._run_id = run_id
        self._session_factory = session_factory

    def _emit_event(self, event: str, payload: dict) -> None:
        sink = getattr(self, "_event_sink", None)
        if sink is None:
            return
        sink.emit(event, self._run_id, payload)

    @staticmethod
    def _safe_int(value) -> int | None:
        if value is None:
            return None
        try:
            return int(str(value))
        except (TypeError, ValueError):
            return None

    def _persist_and_emit_order_open(self, order) -> None:
        sf = getattr(self, "_session_factory", None)
        if sf is None:
            return
        from algotrading_platform.persistence.models import Order

        order_pk = _uuid.uuid4()
        ticket = self._safe_int(getattr(order, "venue_order_id", None))
        sl_val = getattr(order, "sl_trigger_price", None)
        tp_val = getattr(order, "tp_price", None)
        with sf() as s:
            s.add(
                Order(
                    order_id=order_pk,
                    run_id=self._run_id,
                    mt5_ticket=ticket,
                    side="buy" if str(order.order_side).lower().endswith("buy") else "sell",
                    symbol=str(order.instrument_id.symbol),
                    qty=float(order.quantity),
                    entry_price=float(order.avg_px) if getattr(order, "avg_px", None) else None,
                    sl=float(sl_val) if sl_val is not None else None,
                    tp=float(tp_val) if tp_val is not None else None,
                    opened_at=datetime.now(UTC),
                )
            )
            s.commit()
        self._emit_event(
            "order_open",
            {"id": str(order_pk), "ts": datetime.now(UTC).isoformat()},
        )

    def _persist_and_emit_close(self, position) -> None:
        sf = getattr(self, "_session_factory", None)
        if sf is None:
            return
        from algotrading_platform.persistence.models import Close, Order

        close_pk = _uuid.uuid4()
        # Exact close→order link: find the last Order for this run_id with the same mt5_ticket
        # (a Nautilus Position has opening_order_id or venue_position_id).
        ticket = self._safe_int(
            getattr(position, "opening_order_id", None)
            or getattr(position, "venue_position_id", None)
        )
        order_pk: _uuid.UUID | None = None
        with sf() as s:
            if ticket is not None:
                from sqlalchemy import select

                stmt = (
                    select(Order)
                    .where(Order.run_id == self._run_id, Order.mt5_ticket == ticket)
                    .order_by(Order.opened_at.desc())
                    .limit(1)
                )
                row = s.execute(stmt).scalar_one_or_none()
                if row is not None:
                    order_pk = row.order_id
            # Fallback: the last open Order for the run, without a ticket link (lenient).
            if order_pk is None:
                from sqlalchemy import select

                stmt = (
                    select(Order)
                    .where(Order.run_id == self._run_id)
                    .order_by(Order.opened_at.desc())
                    .limit(1)
                )
                row = s.execute(stmt).scalar_one_or_none()
                if row is not None:
                    order_pk = row.order_id
            if order_pk is None:
                # No Order at all for the run — skip the close, don't violate the FK.
                self.log.warning("close without matching order, run_id=%s", self._run_id)
                return
            reason = self._infer_close_reason(position)
            s.add(
                Close(
                    close_id=close_pk,
                    order_id=order_pk,
                    run_id=self._run_id,
                    closed_at=datetime.now(UTC),
                    exit_price=float(position.avg_px_close)
                    if getattr(position, "avg_px_close", None)
                    else None,
                    pnl_usd=float(position.realized_pnl)
                    if getattr(position, "realized_pnl", None)
                    else None,
                    reason=reason,
                )
            )
            s.commit()
        self._emit_event(
            "order_close",
            {"id": str(close_pk), "ts": datetime.now(UTC).isoformat()},
        )

    @staticmethod
    def _infer_close_reason(position) -> str:
        """Heuristic: close reason from the last event type."""
        try:
            last = getattr(position, "last_event", None)
            t = type(last).__name__ if last else ""
            if "Stop" in t:
                return "sl_hit"
            if "Take" in t or "Profit" in t:
                return "tp_hit"
        except Exception:
            pass
        return "manual"

    # Hooks into Nautilus event flow
    def on_order_filled(self, event) -> None:  # pragma: no cover - integration on server
        # OrderFilled carries IDs, not the Order itself — resolve from the cache.
        try:
            order = self.cache.order(event.client_order_id)
            if order is not None:
                self._persist_and_emit_order_open(order)
        except Exception as e:
            # Nautilus' Logger has no .exception(); use .error with the message.
            self.log.error(f"event emit failed (order_open): {e}")

    def on_position_closed(self, event) -> None:  # pragma: no cover - integration on server
        # PositionClosed carries position_id — resolve the Position from the cache.
        try:
            position = self.cache.position(event.position_id)
            if position is not None:
                self._persist_and_emit_close(position)
        except Exception as e:
            self.log.error(f"event emit failed (close): {e}")


