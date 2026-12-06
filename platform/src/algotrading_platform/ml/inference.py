"""Wraps a BaseMLPredictor with seed management + persistence of every predict()
call to the active runs database (Postgres for live, SQLite for research).

The strategy never talks to the database directly. It calls
``InferenceRecorder.run(features)`` and gets back a ``PredictionOutput`` plus
the ``prediction_id`` it was logged under.
"""

from __future__ import annotations

import logging
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np

from algotrading_platform.config.schema import MLDebugConfig
from algotrading_platform.ml.predictor import (
    BaseMLPredictor,
    DebugArtifacts,
    PredictionOutput,
    framework_versions_snapshot,
)
from algotrading_platform.ml.seeds import seed_everything, stable_seed_for
from algotrading_platform.persistence.s3 import S3Client

log = logging.getLogger(__name__)


@dataclass
class InferenceRecord:
    prediction_id: uuid.UUID
    output: PredictionOutput
    inference_seed: int
    debug_artifacts_s3_url: str | None
    debug_summary: dict[str, Any]


PersistFn = Callable[[dict[str, Any]], None]


class InferenceRecorder:
    """Glue between the strategy, predictor, and persistence layer.

    Args:
        run_id: active run id
        predictor: instantiated predictor
        persist: callback invoked with the record dict (the runner wires this to
            either SQLAlchemy session.add(...) or NOTIFY).
        debug_cfg: from RunConfig.ml.debug
        weights_uri / weights_sha256: stamped into every record for replay
        s3_bucket_prefix: where to put heavy debug artifacts, e.g.
            ``s3://algotrading-platform/ml-debug/<run_id>``
        s3_client: optional shared client
    """

    def __init__(
        self,
        *,
        run_id: uuid.UUID,
        predictor: BaseMLPredictor,
        persist: PersistFn,
        debug_cfg: MLDebugConfig,
        weights_uri: str | None,
        weights_sha256: str | None,
        s3_bucket_prefix: str | None = None,
        s3_client: S3Client | None = None,
    ):
        self.run_id = run_id
        self.predictor = predictor
        self.persist = persist
        self.debug_cfg = debug_cfg
        self.weights_uri = weights_uri
        self.weights_sha256 = weights_sha256
        self.s3_bucket_prefix = s3_bucket_prefix
        self.s3_client = s3_client
        self._fw_versions = framework_versions_snapshot()

    def run(self, features: dict[str, Any], *, bar_ts: datetime | None = None) -> InferenceRecord:
        prediction_id = uuid.uuid4()
        seed = stable_seed_for(self.run_id, prediction_id)
        seed_everything(seed)

        out = self.predictor.predict(features)

        # collect debug artifacts under sample-rate gating
        artifacts = self._maybe_capture_debug()
        heavy_url = self._maybe_persist_heavy(artifacts.heavy, prediction_id) if artifacts else None
        summary = artifacts.summary if artifacts else {}

        record = {
            "prediction_id": prediction_id,
            "run_id": self.run_id,
            "ts": datetime.now(UTC),
            "bar_ts": bar_ts,
            "features": _jsonable(features),
            "output": out.to_jsonable(),
            "decision": out.decision,
            "predictor_name": self.predictor.name,
            "predictor_version": self.predictor.version,
            "weights_uri": self.weights_uri,
            "weights_sha256": self.weights_sha256,
            "inference_seed": seed,
            "framework_versions": self._fw_versions,
            "debug_artifacts_s3_url": heavy_url,
            "debug_summary": summary or None,
        }
        self.persist(record)
        return InferenceRecord(
            prediction_id=prediction_id,
            output=out,
            inference_seed=seed,
            debug_artifacts_s3_url=heavy_url,
            debug_summary=summary,
        )

    # ----- debug capture --------------------------------------------------
    def _maybe_capture_debug(self) -> DebugArtifacts | None:
        if not self.debug_cfg.enabled:
            return None
        if random.random() > self.debug_cfg.sample_rate:
            return None
        try:
            return self.predictor.debug_artifacts()
        except Exception as e:  # never let debug capture break the trade
            log.warning("debug_artifacts() raised %s; skipping", e)
            return None

    def _maybe_persist_heavy(self, heavy: dict[str, np.ndarray], prediction_id: uuid.UUID) -> str | None:
        if not heavy:
            return None
        buf = BytesIO()
        np.savez_compressed(buf, **heavy)
        size = buf.tell()
        if size > self.debug_cfg.heavy_max_bytes:
            log.warning(
                "heavy debug artifact %d bytes exceeds limit %d; dropping",
                size, self.debug_cfg.heavy_max_bytes,
            )
            return None
        if self.s3_bucket_prefix and self.s3_client is not None:
            key = f"{self.s3_bucket_prefix.rstrip('/')}/{prediction_id}.npz"
            buf.seek(0)
            self.s3_client.upload_fileobj(buf, key, content_type="application/octet-stream")
            return key
        # local fallback for research
        local = Path.home() / ".algoplat" / "ml-debug" / str(self.run_id)
        local.mkdir(parents=True, exist_ok=True)
        out_path = local / f"{prediction_id}.npz"
        out_path.write_bytes(buf.getvalue())
        return f"file://{out_path}"


def _jsonable(features: dict[str, Any]) -> dict[str, Any]:
    """Convert numpy/datetime values into JSON-friendly forms for storage."""
    out: dict[str, Any] = {}
    for k, v in features.items():
        if isinstance(v, np.ndarray):
            out[k] = v.tolist() if v.size <= 1024 else f"<ndarray shape={v.shape}>"
        elif isinstance(v, (np.floating, np.integer)):
            out[k] = v.item()
        elif isinstance(v, datetime):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out
