"""EventSink — where the runner sends events (prediction / order_open / order_close).

LiveEventSink: publish to Redis pub/sub. The bot listens.
NoopEventSink: does nothing (for backtest / tests).
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Protocol


class EventSink(Protocol):
    def emit(self, event: str, run_id: uuid.UUID, payload: dict[str, Any]) -> None: ...


class NoopEventSink:
    def emit(self, event: str, run_id: uuid.UUID, payload: dict[str, Any]) -> None:
        return


class LiveEventSink:
    """Publishes a JSON payload to Redis pub/sub. The bot subscribes."""

    def __init__(self, redis_client, channel: str = "trading_events"):
        self._redis = redis_client
        self._channel = channel

    def emit(self, event: str, run_id: uuid.UUID, payload: dict[str, Any]) -> None:
        msg = {
            "event": event,
            "run_id": str(run_id),
            **payload,
        }
        self._redis.publish(self._channel, json.dumps(msg, default=str))
