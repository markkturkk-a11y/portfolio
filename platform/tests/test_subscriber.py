import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from algotrading_platform.telegram_bot.subscriber import handle_event


@pytest.mark.asyncio
async def test_handle_event_routes_prediction():
    bot = MagicMock()
    bot.send_photo = AsyncMock()

    fetcher = MagicMock()
    fetcher.fetch_prediction = MagicMock(
        return_value={
            "strategy_name": "rsi_reversal",
            "symbol": "EURUSD",
            "timeframe": "M5",
            "decision": "buy_signal",
            "features": {"RSI": 28},
            "output": {"prob": 0.74},
            "chat_id": -100123,
        }
    )

    chart_renderer = MagicMock()
    chart_renderer.render_for_prediction = AsyncMock(return_value=(b"PNG", "s3://b/charts/x.png"))

    payload = {
        "event": "prediction",
        "run_id": str(uuid.uuid4()),
        "id": str(uuid.uuid4()),
    }

    await handle_event(json.dumps(payload), bot=bot, fetcher=fetcher, chart_renderer=chart_renderer)

    fetcher.fetch_prediction.assert_called_once()
    bot.send_photo.assert_called_once()
    kwargs = bot.send_photo.call_args.kwargs
    assert kwargs["chat_id"] == -100123
    assert "#prediction" in kwargs["caption"]


@pytest.mark.asyncio
async def test_handle_event_skips_missing_chat_id():
    bot = MagicMock()
    bot.send_photo = AsyncMock()
    fetcher = MagicMock()
    fetcher.fetch_prediction = MagicMock(return_value={"chat_id": None})
    chart_renderer = MagicMock()
    payload = {"event": "prediction", "run_id": str(uuid.uuid4()), "id": str(uuid.uuid4())}
    await handle_event(json.dumps(payload), bot=bot, fetcher=fetcher, chart_renderer=chart_renderer)
    bot.send_photo.assert_not_called()


@pytest.mark.asyncio
async def test_handle_event_unknown_type():
    bot = MagicMock()
    bot.send_photo = AsyncMock()
    fetcher = MagicMock()
    chart_renderer = MagicMock()
    payload = {"event": "weird", "run_id": str(uuid.uuid4()), "id": str(uuid.uuid4())}
    await handle_event(json.dumps(payload), bot=bot, fetcher=fetcher, chart_renderer=chart_renderer)
    bot.send_photo.assert_not_called()
