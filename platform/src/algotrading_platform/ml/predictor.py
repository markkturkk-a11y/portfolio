"""ML predictor interface used by strategies.

The runner wraps every ``predict`` call with seed-management and persists
features/output/debug artifacts so an offline replay can reproduce the result.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class PredictionOutput:
    """Normalized predictor output. Stored as JSONB in ``predictions.output``."""

    decision: str            # 'buy' | 'sell' | 'skip'
    score: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_jsonable(self) -> dict[str, Any]:
        return {"decision": self.decision, "score": self.score, "extra": self.extra}


@dataclass
class DebugArtifacts:
    """Optional debug data captured around a predict() call.

    summary -> goes into ``predictions.debug_summary`` (JSONB, lightweight).
    heavy   -> serialized to S3 as a single .npz file (numpy arrays).
    """

    summary: dict[str, Any] = field(default_factory=dict)
    heavy: dict[str, np.ndarray] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.summary and not self.heavy


class BaseMLPredictor(ABC):
    """Subclass to plug a model into the strategy pipeline.

    The runner owns lifecycle: it instantiates the predictor once, calls
    ``load(weights_path)``, then ``predict(features)`` for every bar.
    """

    name: str = "BaseMLPredictor"
    version: str = "0.0.0"

    def load(self, weights_path: str) -> None:
        """Load model weights. Default no-op for predictors that don't use weights."""
        return None

    @abstractmethod
    def predict(self, features: dict[str, Any]) -> PredictionOutput:
        ...

    def debug_artifacts(self) -> DebugArtifacts:
        """Override to capture debug data from the most recent predict() call."""
        return DebugArtifacts()


class NullPredictor(BaseMLPredictor):
    """Strategies without an ML component use this so the pipeline stays uniform."""

    name = "NullPredictor"
    version = "1.0.0"

    def predict(self, features: dict[str, Any]) -> PredictionOutput:
        return PredictionOutput(decision="skip")


def framework_versions_snapshot() -> dict[str, str]:
    """Return versions of common ML libs at runtime. Used for replay reproducibility."""
    out: dict[str, str] = {}
    for mod_name in ("numpy", "pandas", "torch", "transformers", "scikit-learn", "xgboost", "lightgbm"):
        try:
            mod = __import__(mod_name)
            out[mod_name] = getattr(mod, "__version__", "unknown")
        except Exception:
            continue
    return out
