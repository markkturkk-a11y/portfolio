"""Demo strategy: periodic parameter recalculation via the cron-style hook.

Shows how to use ``BaseFXStrategy.recalc_params`` together with
``recalc_interval_secs`` to re-tune parameters on a fixed cadence. The same
override runs in BOTH backtest (driven by simulated data time) and live (driven
by wall-clock time) — Nautilus' clock handles the difference, you write one
method.

Usage in YAML::

    strategy:
      name: examples.adaptive_risk:AdaptiveRisk
    params:
      recalc_interval_secs: 3600   # re-tune risk every simulated/real hour
      sl_pips: 20
      tp_pips: 40

IMPORTANT: ``recalc_params`` runs on the engine thread with no built-in
throttling. Keep it cheap. If you must do heavy work, offload it yourself
(e.g. hand it to your own executor and apply the result on the next call) so a
fleet of strategies recalculating at once does not stall the system.
"""

from __future__ import annotations

from nautilus_trader.model.data import BarType

from algotrading_platform.strategies.base import BaseFXConfig, BaseFXStrategy


class AdaptiveRiskConfig(BaseFXConfig, frozen=True, kw_only=True):
    sl_pips: float = 20.0
    tp_pips: float = 40.0
    # recalc_interval_secs is inherited from BaseFXConfig (None = disabled).


class AdaptiveRisk(BaseFXStrategy):
    Config = AdaptiveRiskConfig

    def __init__(self, config: AdaptiveRiskConfig):
        super().__init__(config)
        self._recent_returns: list[float] = []
        self._last_close: float | None = None

    def on_start(self) -> None:
        # super().on_start() arms the recalc timer when recalc_interval_secs is set.
        super().on_start()
        self.subscribe_bars(BarType.from_str(self.config.bar_type))

    def on_bar(self, bar) -> None:
        close = float(bar.close)
        if self._last_close is not None and self._last_close > 0:
            self._recent_returns.append((close - self._last_close) / self._last_close)
            # bound memory; recalc reads this rolling window
            self._recent_returns = self._recent_returns[-500:]
        self._last_close = close

    def recalc_params(self) -> None:
        """Re-tune risk_pct from realized volatility of the recent window.

        Higher volatility → smaller risk per trade. This mutates the live
        ``risk_pct`` used by the base order helpers. The config object is frozen,
        so we keep the adaptive value as an instance attribute and read it in
        sizing; here we simply log + cache it as an illustration.
        """
        if len(self._recent_returns) < 20:
            return
        mean = sum(self._recent_returns) / len(self._recent_returns)
        var = sum((r - mean) ** 2 for r in self._recent_returns) / len(self._recent_returns)
        vol = var ** 0.5
        # scale base risk down as vol rises; clamp to a sane band
        base = self.config.risk_pct
        scaled = base / (1.0 + vol * 100.0)
        self._adaptive_risk_pct = max(0.1, min(base, scaled))
        self.log.info(
            f"recalc_params: vol={vol:.5f} risk_pct {base:.2f} -> {self._adaptive_risk_pct:.2f}"
        )
