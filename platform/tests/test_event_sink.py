import json
import uuid
from unittest.mock import MagicMock

from algotrading_platform.persistence.event_sink import (
    LiveEventSink,
    NoopEventSink,
)


def test_noop_does_nothing():
    sink = NoopEventSink()
    sink.emit("prediction", uuid.uuid4(), {"id": "x"})


def test_live_publishes_to_redis():
    redis = MagicMock()
    sink = LiveEventSink(redis_client=redis, channel="trading_events")
    run_id = uuid.uuid4()
    sink.emit("order_open", run_id, {"id": "ord-1", "ts": "2026-05-24T10:00:00Z"})
    assert redis.publish.call_count == 1
    args, _ = redis.publish.call_args
    assert args[0] == "trading_events"
    payload = json.loads(args[1])
    assert payload["event"] == "order_open"
    assert payload["run_id"] == str(run_id)
    assert payload["id"] == "ord-1"
