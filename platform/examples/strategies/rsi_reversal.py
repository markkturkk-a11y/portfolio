"""Demo strategy: RSI mean-reversion with optional ML filter.

Usage in YAML::

    strategy:
      name: examples.rsi_reversal:RSIReversal
    params:
      rsi_period: 14
      oversold: 30
      overbought: 70
      sl_pips: 20
      tp_pips: 40
"""

from __future__ import annotations

from datetime import UTC
from typing import Any

from nautilus_trader.indicators.momentum import RelativeStrengthIndex
from nautilus_trader.model.data import BarType

from algotrading_platform.strategies.base import BaseFXConfig, BaseFXStrategy


class RSIReversalConfig(BaseFXConfig, frozen=True, kw_only=True):
    rsi_period: int = 14
    oversold: float = 30.0
    overbought: float = 70.0
    sl_pips: float = 20.0
    tp_pips: float = 40.0


class RSIReversal(BaseFXStrategy):
    Config = RSIReversalConfig

    def __init__(self, config: RSIReversalConfig):
        super().__init__(config)
        self.rsi: RelativeStrengthIndex | None = None
        # Injected by the runner before start():
        self.recorder: Any | None = None

    def on_start(self) -> None:
        super().on_start()
        self.rsi = RelativeStrengthIndex(self.config.rsi_period)
        bar_type = BarType.from_str(self.config.bar_type)
        self.register_indicator_for_bars(bar_type, self.rsi)
        self.subscribe_bars(bar_type)

    def warmup_bars_required(self) -> int:
        # Wilder's RSI needs ~2x the period to stabilize after seeding;
        # asking for that many bars ahead means we can trade from the very
        # first bar after data.start instead of waiting.
        return self.config.rsi_period * 2

    def on_bar(self, bar) -> None:
        from datetime import datetime

        self._maybe_roll_day(bar.ts_event)
        if not hasattr(self, "_bar_count"):
            self._bar_count = 0
            self._rsi_min = 1.0
            self._rsi_max = 0.0
        self._bar_count += 1
        if self.rsi.initialized:
            v = self.rsi.value
            if v < self._rsi_min:
                self._rsi_min = v
            if v > self._rsi_max:
                self._rsi_max = v
            if self._bar_count % 1000 == 0:
                self.log.info(
                    f"bar #{self._bar_count} rsi={v:.3f} (min={self._rsi_min:.3f} max={self._rsi_max:.3f})"
                )
        if not self.rsi.initialized:
            return

        # ML filter (optional). Only the strategy decides what to feed in.
        decision_override = None
        if self.recorder is not None:
            features = {
                "rsi": float(self.rsi.value),
                "close": float(bar.close),
                "high": float(bar.high),
                "low": float(bar.low),
            }
            bar_dt = datetime.fromtimestamp(bar.ts_event / 1e9, tz=UTC)
            rec = self.recorder.run(features, bar_ts=bar_dt)
            if rec.output.decision == "skip":
                decision_override = "skip"

        if decision_override == "skip":
            return

        # First detect signals so we always log them; then only act if flat.
        if self.rsi.value < self.config.oversold:
            self.log.info(f"BUY signal: rsi={self.rsi.value:.3f} < {self.config.oversold}")
            if not self.cache.positions_open(instrument_id=self.config.instrument_id):
                self.buy_with_sl_tp(self.config.sl_pips, self.config.tp_pips)
        elif self.rsi.value > self.config.overbought:
            self.log.info(f"SELL signal: rsi={self.rsi.value:.3f} > {self.config.overbought}")
            if not self.cache.positions_open(instrument_id=self.config.instrument_id):
                self.sell_with_sl_tp(self.config.sl_pips, self.config.tp_pips)
