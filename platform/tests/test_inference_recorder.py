from __future__ import annotations

import uuid

import numpy as np

from algotrading_platform.config.schema import MLDebugConfig
from algotrading_platform.ml.inference import InferenceRecorder
from algotrading_platform.ml.predictor import (
    BaseMLPredictor,
    DebugArtifacts,
    PredictionOutput,
)


class FakePredictor(BaseMLPredictor):
    name = "FakePredictor"
    version = "1.0.0"

    def __init__(self):
        self.calls = 0
        self._last_features = None

    def predict(self, features):
        self.calls += 1
        self._last_features = features
        return PredictionOutput(decision="buy", score=0.7, extra={"why": "test"})

    def debug_artifacts(self):
        return DebugArtifacts(
            summary={"last_n_features": list(self._last_features.keys())},
            heavy={"latents": np.zeros((4, 4), dtype=np.float32)},
        )


def test_recorder_persists_record(tmp_path):
    captured = []
    rec = InferenceRecorder(
        run_id=uuid.uuid4(),
        predictor=FakePredictor(),
        persist=lambda r: captured.append(r),
        debug_cfg=MLDebugConfig(enabled=True, heavy_max_bytes=10_000_000, sample_rate=1.0),
        weights_uri="s3://x/y.pt",
        weights_sha256="deadbeef" * 8,
    )
    out = rec.run({"rsi": 28.4, "close": 1.085}, bar_ts=None)
    assert out.output.decision == "buy"
    assert len(captured) == 1
    record = captured[0]
    assert record["predictor_name"] == "FakePredictor"
    assert record["weights_sha256"] == "deadbeef" * 8
    assert record["inference_seed"] is not None
    # heavy artifact persisted to local fallback (file://)
    assert record["debug_artifacts_s3_url"] is not None
    assert record["debug_artifacts_s3_url"].startswith("file://")


def test_recorder_skips_heavy_when_disabled(tmp_path):
    captured = []
    rec = InferenceRecorder(
        run_id=uuid.uuid4(),
        predictor=FakePredictor(),
        persist=lambda r: captured.append(r),
        debug_cfg=MLDebugConfig(enabled=False, sample_rate=1.0),
        weights_uri=None,
        weights_sha256=None,
    )
    rec.run({"x": 1}, bar_ts=None)
    assert captured[0]["debug_artifacts_s3_url"] is None
    assert captured[0]["debug_summary"] in (None, {})
