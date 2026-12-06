from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Forecast:
    """Model prediction output with uncertainty bounds."""

    median: np.ndarray
    lower: np.ndarray  # e.g. 10th percentile
    upper: np.ndarray  # e.g. 90th percentile

    @property
    def horizon(self) -> int:
        return len(self.median)

    @property
    def slope(self) -> float:
        """Price change from first to last forecast point."""
        return float(self.median[-1] - self.median[0])

    def direction(self, threshold: float = 0.0) -> str:
        s = self.slope
        if abs(s) < threshold:
            return "neutral"
        return "bull" if s > 0 else "bear"


class BasePredictor(ABC):
    """Abstract base class for all prediction models."""

    @abstractmethod
    def predict(self, context: np.ndarray, horizon: int) -> Forecast:
        """Generate a forecast.

        Args:
            context: 1-D array of historical close prices.
            horizon: number of steps to predict forward.

        Returns:
            Forecast with median, lower, upper arrays.
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique identifier for this predictor configuration."""
        ...
