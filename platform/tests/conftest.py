from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_algoplat_home(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ALGOPLAT_HOME", str(tmp_path / ".algoplat"))
    yield


@pytest.fixture
def sqlite_session(tmp_path):
    """In-file SQLite session with SQLAlchemy tables created, for live-logic tests."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from algotrading_platform.persistence.models import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
