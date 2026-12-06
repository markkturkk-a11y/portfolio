"""Database engine factories.

- async (asyncpg) for live runtime (FastAPI, Telegram bot, runners)
- sync (sqlite) for local research backtest results
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from algotrading_platform.persistence.models import Base


def default_local_db_path() -> Path:
    home = Path(os.environ.get("ALGOPLAT_HOME", Path.home() / ".algoplat"))
    home.mkdir(parents=True, exist_ok=True)
    return home / "runs.db"


def make_local_engine(db_path: Path | None = None):
    """Synchronous SQLite engine for local research."""
    path = db_path or default_local_db_path()
    engine = create_engine(f"sqlite:///{path}", future=True)
    Base.metadata.create_all(engine)
    return engine


def make_local_session(db_path: Path | None = None) -> sessionmaker[Session]:
    engine = make_local_engine(db_path)
    return sessionmaker(engine, expire_on_commit=False, future=True)


@contextmanager
def local_session(db_path: Path | None = None):
    SessionLocal = make_local_session(db_path)
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def make_async_engine(dsn: str | None = None):
    """Async asyncpg engine for live runtime.

    DSN example: postgresql+asyncpg://user:pass@host:5432/algoplat
    """
    dsn = dsn or os.environ.get("ALGOPLAT_PG_DSN")
    if not dsn:
        raise RuntimeError("ALGOPLAT_PG_DSN env var not set")
    return create_async_engine(dsn, future=True, pool_pre_ping=True)


def make_async_session(dsn: str | None = None) -> async_sessionmaker[AsyncSession]:
    engine = make_async_engine(dsn)
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def async_session(dsn: str | None = None):
    SessionLocal = make_async_session(dsn)
    s = SessionLocal()
    try:
        yield s
        await s.commit()
    except Exception:
        await s.rollback()
        raise
    finally:
        await s.close()
