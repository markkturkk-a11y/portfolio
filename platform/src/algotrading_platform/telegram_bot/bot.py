"""Main entrypoint: starts polling + the Redis subscriber loop."""

from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from algotrading_platform.persistence.s3 import S3Client
from algotrading_platform.telegram_bot.chart_renderer import ChartRenderer
from algotrading_platform.telegram_bot.handlers import router
from algotrading_platform.telegram_bot.middleware import WhitelistMiddleware
from algotrading_platform.telegram_bot.subscriber import EventFetcher, handle_event

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)


async def _redis_loop(bot: Bot, fetcher, chart_renderer):
    """Subscription to trading_events with auto-reconnect.

    redis.asyncio kills an idle pubsub connection via socket_timeout, and `listen()`
    raises it to the caller. We wrap it in while True + use `get_message(timeout=...)`
    instead of `listen()` — it returns None on timeout instead of an exception.
    """
    import asyncio

    import redis.asyncio as redis_async

    url = os.environ.get("REDIS_URL", "redis://redis:6379/0")
    while True:
        try:
            r = redis_async.from_url(url, socket_keepalive=True, health_check_interval=30)
            ps = r.pubsub()
            await ps.subscribe("trading_events")
            log.info("subscribed to trading_events")
            while True:
                msg = await ps.get_message(ignore_subscribe_messages=True, timeout=30)
                if msg is None:
                    continue
                if msg.get("type") != "message":
                    continue
                try:
                    data = msg["data"]
                    if isinstance(data, bytes):
                        data = data.decode()
                    await handle_event(data, bot=bot, fetcher=fetcher, chart_renderer=chart_renderer)
                except Exception:
                    log.exception("handle_event failed")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("redis loop crashed, reconnecting in 5s")
            await asyncio.sleep(5)


async def _main():
    token = os.environ["TG_BOT_TOKEN"]
    bot = Bot(token=token)
    dp = Dispatcher()

    db_url = os.environ.get("DATABASE_URL", "sqlite:///:memory:").replace("+asyncpg", "")
    engine = create_engine(db_url, future=True)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    dp.message.middleware(WhitelistMiddleware(SessionLocal))
    dp.callback_query.middleware(WhitelistMiddleware(SessionLocal))
    dp.include_router(router)

    s3 = S3Client()

    # MT5 RPyC client for chart rendering — reuses the first MT5 container.
    # If the variables are missing, we render text placeholders (we don't crash).
    mt5_host = os.environ.get("CHART_MT5_HOST")
    mt5_port = int(os.environ.get("CHART_MT5_PORT", "8001")) if mt5_host else None

    def _mt5_factory():
        if not mt5_host:
            return None
        try:
            from algotrading_platform.adapters.mt5.client import RemoteMT5Client

            return RemoteMT5Client(host=mt5_host, port=mt5_port)
        except Exception as e:
            log.warning("MT5 chart client init failed: %s", e)
            return None

    chart_renderer = ChartRenderer(s3, mt5_client_factory=_mt5_factory)
    fetcher = EventFetcher(SessionLocal)

    # Daily digest cron
    digest_cron = os.environ.get("DIGEST_CRON", "0 9 * * *")  # 09:00 UTC daily
    scheduler = None
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        from algotrading_platform.telegram_bot.digest import schedule_digest

        scheduler = AsyncIOScheduler(timezone="UTC")
        schedule_digest(scheduler, bot, SessionLocal, digest_cron)
        scheduler.start()
    except Exception:
        log.exception("digest scheduler failed to start")

    polling_task = asyncio.create_task(dp.start_polling(bot))
    redis_task = asyncio.create_task(_redis_loop(bot, fetcher, chart_renderer))
    try:
        await asyncio.gather(polling_task, redis_task)
    finally:
        if scheduler is not None:
            try:
                scheduler.shutdown(wait=False)
            except Exception:
                pass


def run():
    asyncio.run(_main())
