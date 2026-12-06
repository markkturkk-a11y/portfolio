"""FastAPI app factory + dependency container + health-check loop."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from algotrading_platform.control_plane.account_manager import AccountManager
from algotrading_platform.control_plane.creds import CredsCipher
from algotrading_platform.control_plane.routes import build_router
from algotrading_platform.control_plane.runner_manager import RunnerManager

log = logging.getLogger(__name__)

HEALTH_TICK_SEC = 30


@dataclass
class Deps:
    session_factory: Callable
    account_manager: AccountManager
    runner_manager: RunnerManager
    redis_client: object | None = None


def _make_redis():
    try:
        import redis as redis_lib

        return redis_lib.from_url(os.environ.get("REDIS_URL", "redis://redis:6379/0"))
    except Exception as e:
        log.warning("redis init failed (alerts disabled): %s", e)
        return None


def _handle_failed_runs(deps: Deps, failed_ids: list) -> None:
    """For each failed run: UPDATE runs.status=failed, release MT5 account, publish alert."""
    if not failed_ids:
        return
    from algotrading_platform.persistence.models import Run

    with deps.session_factory() as s:
        for run_id in failed_ids:
            row = s.get(Run, run_id)
            if row is not None:
                row.status = "failed"
                row.ended_at = datetime.now(UTC)
                row.stop_reason = "crashed_3x"
            deps.account_manager.release(s, run_id)
        s.commit()
    if deps.redis_client is not None:
        for run_id in failed_ids:
            try:
                deps.redis_client.publish(
                    "trading_events",
                    json.dumps(
                        {
                            "event": "runner_failed",
                            "run_id": str(run_id),
                            "id": str(run_id),
                            "ts": datetime.now(UTC).isoformat(),
                        }
                    ),
                )
            except Exception:
                log.exception("redis publish failed for run %s", run_id)


async def _health_check_loop(deps: Deps):
    log.info("health-check loop started (interval=%ds)", HEALTH_TICK_SEC)
    while True:
        try:
            failed = deps.runner_manager.tick()
            if failed:
                _handle_failed_runs(deps, failed)
        except Exception:
            log.exception("health-check tick failed")
        await asyncio.sleep(HEALTH_TICK_SEC)


def _resolve_sync_db_url() -> str:
    url = os.environ.get("DATABASE_URL", "sqlite:///:memory:")
    return url.replace("+asyncpg", "")


def create_app(testing: bool = False) -> tuple[FastAPI, Deps]:
    cipher = CredsCipher.from_env()
    account_manager = AccountManager(cipher)
    runner_manager = RunnerManager(logs_dir=os.environ.get("RUNS_LOGS_DIR", "/tmp/runs_logs"))

    engine = create_engine(_resolve_sync_db_url(), future=True)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    deps = Deps(
        session_factory=session_factory,
        account_manager=account_manager,
        runner_manager=runner_manager,
        redis_client=None if testing else _make_redis(),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task: asyncio.Task | None = None
        if not testing:
            task = asyncio.create_task(_health_check_loop(deps))
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            # Graceful stop of all runners on control plane shutdown.
            try:
                deps.runner_manager.stop_all(timeout=10)
            except Exception:
                log.exception("stop_all on shutdown failed")

    app = FastAPI(title="algoplat control plane", lifespan=lifespan)
    app.include_router(build_router(deps))
    return app, deps


app: FastAPI | None = None
_deps: Deps | None = None

if not os.environ.get("ALGOPLAT_NO_APP"):
    try:
        app, _deps = create_app()
    except RuntimeError:
        pass
