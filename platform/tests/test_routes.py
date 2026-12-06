import uuid
from unittest.mock import MagicMock

import pytest
import yaml
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient


@pytest.fixture
def app_with_mocks(monkeypatch, tmp_path):
    monkeypatch.setenv("CP_API_TOKEN", "secret")
    monkeypatch.setenv("MT5_CREDS_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/cp.db")
    monkeypatch.setenv("RUNS_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("ALGOPLAT_NO_APP", "1")

    # Schema setup
    from sqlalchemy import create_engine

    from algotrading_platform.persistence.models import Base, Mt5Account
    engine = create_engine(f"sqlite:///{tmp_path}/cp.db", future=True)
    Base.metadata.create_all(engine)

    from algotrading_platform.control_plane.app import create_app
    app, deps = create_app(testing=True)

    cipher = deps.account_manager._cipher
    with deps.session_factory() as s:
        s.add(Mt5Account(
            account_id="demo_001",
            terminal_host="mt5-1",
            terminal_port=18812,
            login_enc=cipher.encrypt("12345"),
            password_enc=cipher.encrypt("p"),
        ))
        s.commit()

    deps.runner_manager.spawn = MagicMock()
    return app, deps


def test_unauth_returns_401(app_with_mocks):
    app, _ = app_with_mocks
    c = TestClient(app)
    r = c.get("/runs")
    assert r.status_code == 401


def _make_cfg() -> dict:
    return {
        "strategy": {"name": "x.X", "s3_source": "s3://b/k.py", "class": "X"},
        "ml": {"enabled": False},
        "params": {},
        "data": {"symbol": "EUR/USD", "timeframes": ["M5"], "start": "2024-01-01", "end": "2024-02-01"},
        "venue": {"leverage": 30, "starting_balance": 10000},
        "live": {"duration_hours": 1},
    }


def test_post_runs_creates_run(app_with_mocks):
    app, deps = app_with_mocks
    c = TestClient(app)
    r = c.post(
        "/runs",
        json={"config_yaml": yaml.safe_dump(_make_cfg()), "duration_hours": 1},
        headers={"Authorization": "Bearer secret"},
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["run_id"]
    uuid.UUID(run_id)
    deps.runner_manager.spawn.assert_called_once()


def test_post_runs_no_accounts_returns_503(app_with_mocks):
    app, deps = app_with_mocks
    from algotrading_platform.persistence.models import Mt5Account
    with deps.session_factory() as s:
        s.query(Mt5Account).delete()
        s.commit()
    c = TestClient(app)
    r = c.post(
        "/runs",
        json={"config_yaml": yaml.safe_dump(_make_cfg()), "duration_hours": 1},
        headers={"Authorization": "Bearer secret"},
    )
    assert r.status_code == 503


def test_list_runs_returns_recent(app_with_mocks):
    app, deps = app_with_mocks
    c = TestClient(app)
    c.post(
        "/runs",
        json={"config_yaml": yaml.safe_dump(_make_cfg()), "duration_hours": 1},
        headers={"Authorization": "Bearer secret"},
    )
    r = c.get("/runs", headers={"Authorization": "Bearer secret"})
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) >= 1
    assert rows[0]["status"] == "starting"
