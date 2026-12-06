"""Test strategy that opens a market trade instantly on the very first tick to verify the MT5 adapter."""

from __future__ import annotations

from nautilus_trader.model.data import QuoteTick

from algotrading_platform.strategies.base import BaseFXConfig, BaseFXStrategy


class InstantTradeConfig(BaseFXConfig, frozen=True, kw_only=True):
    sl_pips: float = 10.0
    tp_pips: float = 20.0


class InstantTrade(BaseFXStrategy):
    Config = InstantTradeConfig

    def __init__(self, config: InstantTradeConfig):
        super().__init__(config)
        self._traded = False

    def on_start(self) -> None:
        super().on_start()
        self.log.info("InstantTrade strategy initialized. Waiting for the first quote tick to place a trade...")
        self.subscribe_quote_ticks(self.config.instrument_id)

    def on_quote_tick(self, tick: QuoteTick) -> None:
        if self._traded:
            return

        self.log.info(f"Received quote tick (Bid: {tick.bid_price}, Ask: {tick.ask_price}). Placing an INSTANT BUY order for testing!")

        try:
            self.buy_with_sl_tp(self.config.sl_pips, self.config.tp_pips)
            self.log.info("BUY order successfully submitted to the execution engine!")
            self._traded = True
        except Exception as e:
            self.log.error(f"Failed to place buy order: {e}")
