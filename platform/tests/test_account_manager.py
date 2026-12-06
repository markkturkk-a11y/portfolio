import uuid

import pytest

from algotrading_platform.control_plane.account_manager import (
    AccountManager,
    NoAccountsAvailable,
)
from algotrading_platform.control_plane.creds import CredsCipher, generate_key
from algotrading_platform.persistence.models import Mt5Account


@pytest.fixture
def cipher():
    return CredsCipher(generate_key())


@pytest.fixture
def two_accounts(sqlite_session, cipher):
    sqlite_session.add(
        Mt5Account(
            account_id="demo_001",
            terminal_host="mt5-1",
            terminal_port=18812,
            login_enc=cipher.encrypt("12345"),
            password_enc=cipher.encrypt("p1"),
        )
    )
    sqlite_session.add(
        Mt5Account(
            account_id="demo_002",
            terminal_host="mt5-2",
            terminal_port=18812,
            login_enc=cipher.encrypt("67890"),
            password_enc=cipher.encrypt("p2"),
        )
    )
    sqlite_session.commit()


def test_acquire_returns_account(sqlite_session, cipher, two_accounts):
    mgr = AccountManager(cipher)
    run_id = uuid.uuid4()
    acc = mgr.acquire(sqlite_session, run_id)
    assert acc.account_id in {"demo_001", "demo_002"}
    assert acc.login in {"12345", "67890"}
    assert acc.terminal_host.startswith("mt5-")


def test_acquire_marks_reserved(sqlite_session, cipher, two_accounts):
    mgr = AccountManager(cipher)
    run_id = uuid.uuid4()
    mgr.acquire(sqlite_session, run_id)
    sqlite_session.commit()
    reserved = sqlite_session.query(Mt5Account).filter_by(reserved_by_run=run_id).all()
    assert len(reserved) == 1


def test_acquire_all_taken_raises(sqlite_session, cipher, two_accounts):
    mgr = AccountManager(cipher)
    mgr.acquire(sqlite_session, uuid.uuid4())
    mgr.acquire(sqlite_session, uuid.uuid4())
    sqlite_session.commit()
    with pytest.raises(NoAccountsAvailable):
        mgr.acquire(sqlite_session, uuid.uuid4())


def test_release(sqlite_session, cipher, two_accounts):
    mgr = AccountManager(cipher)
    run_id = uuid.uuid4()
    acc = mgr.acquire(sqlite_session, run_id)
    sqlite_session.commit()
    mgr.release(sqlite_session, run_id)
    sqlite_session.commit()
    row = sqlite_session.query(Mt5Account).filter_by(account_id=acc.account_id).one()
    assert row.reserved_by_run is None
    assert row.reserved_at is None


def test_get_for_run(sqlite_session, cipher, two_accounts):
    mgr = AccountManager(cipher)
    run_id = uuid.uuid4()
    mgr.acquire(sqlite_session, run_id)
    sqlite_session.commit()
    found = mgr.get_for_run(sqlite_session, run_id)
    assert found is not None
    assert found.login in {"12345", "67890"}
    assert mgr.get_for_run(sqlite_session, uuid.uuid4()) is None
