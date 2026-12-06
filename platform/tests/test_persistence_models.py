"""Smoke test: SQLite metadata creates without error and we can insert/select Run rows."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from algotrading_platform.persistence.db import local_session
from algotrading_platform.persistence.models import Prediction, Run


def test_insert_run_and_prediction(tmp_path, monkeypatch):
    monkeypatch.setenv("ALGOPLAT_HOME", str(tmp_path))
    run_id = uuid.uuid4()
    with local_session() as s:
        s.add(Run(
            run_id=run_id,
            config_yaml={"strategy": {"name": "x"}},
            config_hash="abc",
            strategy_name="x",
            symbol="EURUSD",
            timeframes=["M5"],
            mode="backtest",
            status="running",
            starting_balance=100000,
        ))

    pid = uuid.uuid4()
    with local_session() as s:
        s.add(Prediction(
            prediction_id=pid,
            run_id=run_id,
            ts=datetime.now(UTC),
            features={"rsi": 28.4},
            output={"decision": "buy"},
            decision="buy",
            predictor_name="Fake",
            predictor_version="1.0.0",
            inference_seed=1234,
            framework_versions={"numpy": "1.26"},
        ))

    with local_session() as s:
        loaded = s.get(Run, run_id)
        assert loaded.symbol == "EURUSD"
        assert len(loaded.predictions) == 1
        assert loaded.predictions[0].decision == "buy"
