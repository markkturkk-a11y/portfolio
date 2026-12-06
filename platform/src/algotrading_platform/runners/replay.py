"""Offline replay of a single saved prediction.

Reads the recorded ``predictions`` row, reconstructs the predictor, sets the
same seed, calls ``predict()`` and diffs the new output against the stored one.
A non-empty diff signals non-determinism somewhere (model, RNG, framework version).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from algotrading_platform.ml.loader import load_weights
from algotrading_platform.ml.predictor import (
    PredictionOutput,
    framework_versions_snapshot,
)
from algotrading_platform.ml.seeds import seed_everything
from algotrading_platform.persistence.db import local_session
from algotrading_platform.persistence.models import Prediction
from algotrading_platform.runners.loading import resolve_class

log = logging.getLogger(__name__)


def replay_prediction(prediction_id: str) -> dict[str, Any]:
    pid = uuid.UUID(prediction_id)
    with local_session() as s:
        pred = s.get(Prediction, pid)
        if pred is None:
            raise LookupError(f"prediction {prediction_id} not found in local DB")
        run = pred.run

    if pred.predictor_name is None:
        raise ValueError("prediction has no predictor_name; cannot replay")

    PredCls = resolve_class(pred.predictor_name)
    predictor = PredCls()
    if pred.weights_uri:
        loaded = load_weights(pred.weights_uri, expected_sha256=pred.weights_sha256)
        predictor.load(str(loaded.local_path))

    if pred.inference_seed is not None:
        seed_everything(int(pred.inference_seed))

    new_out: PredictionOutput = predictor.predict(pred.features or {})
    stored = pred.output or {}
    diff = _diff(stored, new_out.to_jsonable())

    current_versions = framework_versions_snapshot()
    version_diff = {
        k: {"recorded": pred.framework_versions.get(k), "current": current_versions.get(k)}
        for k in set(pred.framework_versions or {}) | set(current_versions)
        if (pred.framework_versions or {}).get(k) != current_versions.get(k)
    }

    return {
        "prediction_id": prediction_id,
        "run_id": str(run.run_id) if run else None,
        "predictor": f"{pred.predictor_name}@{pred.predictor_version}",
        "weights_sha256": pred.weights_sha256,
        "inference_seed": pred.inference_seed,
        "stored_output": stored,
        "new_output": new_out.to_jsonable(),
        "diff": diff,
        "framework_version_drift": version_diff,
        "matches": not diff and not version_diff,
    }


def _diff(a: dict, b: dict) -> dict:
    out = {}
    for k in set(a) | set(b):
        if a.get(k) != b.get(k):
            out[k] = {"stored": a.get(k), "new": b.get(k)}
    return out
