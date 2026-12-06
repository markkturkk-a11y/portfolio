from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum


class SignalDirection(Enum):
    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"


@dataclass(frozen=True)
class Signal:
    """Trading signal produced by a strategy."""

    direction: SignalDirection
    stop_loss: float | None = None
    take_profit: float | None = None
    size: int | None = None
    metadata: dict | None = None  # strategy-specific debug info


class BaseStrategy(ABC):
    """Abstract base class for trading strategies.

    A strategy receives market state and produces trading signals.
    It is decoupled from the backtesting engine — no backtrader dependency here.
    """

    @abstractmethod
    def on_bar(self, market_state: dict) -> Signal:
        """Evaluate current market state and produce a signal.

        Args:
            market_state: dict with keys like 'datetime', 'close', 'equity',
                          'position', 'data' (dict of DataFrames), etc.

        Returns:
            Signal indicating buy/sell/hold with optional SL/TP.
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        ...
