"""Tests for Bybit account reservation + native-adapter config glue."""

from __future__ import annotations

import uuid

import pytest

from algotrading_platform.control_plane.account_manager import (
    AccountManager,
    NoAccountsAvailable,
)
from algotrading_platform.control_plane.creds import CredsCipher, generate_key
from algotrading_platform.persistence.models import BybitAccount


@pytest.fixture
def cipher():
    return CredsCipher(generate_key())


@pytest.fixture
def bybit_accounts(sqlite_session, cipher):
    sqlite_session.add(
        BybitAccount(
            account_id="demo_btc",
            environment="demo",
            product_type="linear",
            api_key_enc=cipher.encrypt("KEY_DEMO"),
            api_secret_enc=cipher.encrypt("SECRET_DEMO"),
        )
    )
    sqlite_session.add(
        BybitAccount(
            account_id="testnet_btc",
            environment="testnet",
            product_type="linear",
            api_key_enc=cipher.encrypt("KEY_TEST"),
            api_secret_enc=cipher.encrypt("SECRET_TEST"),
        )
    )
    sqlite_session.commit()


# ===== account manager ======================================================

def test_acquire_bybit_returns_decrypted(sqlite_session, cipher, bybit_accounts):
    mgr = AccountManager(cipher)
    acc = mgr.acquire_bybit(sqlite_session, uuid.uuid4())
    assert acc.account_id in {"demo_btc", "testnet_btc"}
    assert acc.api_key in {"KEY_DEMO", "KEY_TEST"}
    assert acc.api_secret in {"SECRET_DEMO", "SECRET_TEST"}


def test_acquire_bybit_environment_filter(sqlite_session, cipher, bybit_accounts):
    mgr = AccountManager(cipher)
    acc = mgr.acquire_bybit(sqlite_session, uuid.uuid4(), environment="testnet")
    assert acc.account_id == "testnet_btc"
    assert acc.environment == "testnet"


def test_acquire_bybit_marks_reserved(sqlite_session, cipher, bybit_accounts):
    mgr = AccountManager(cipher)
    rid = uuid.uuid4()
    acc = mgr.acquire_bybit(sqlite_session, rid, environment="demo")
    fetched = mgr.get_bybit_for_run(sqlite_session, rid)
    assert fetched is not None
    assert fetched.account_id == acc.account_id


def test_acquire_bybit_none_left_for_env_raises(sqlite_session, cipher, bybit_accounts):
    mgr = AccountManager(cipher)
    mgr.acquire_bybit(sqlite_session, uuid.uuid4(), environment="demo")
    with pytest.raises(NoAccountsAvailable):
        mgr.acquire_bybit(sqlite_session, uuid.uuid4(), environment="demo")


def test_release_bybit_frees_account(sqlite_session, cipher, bybit_accounts):
    mgr = AccountManager(cipher)
    rid = uuid.uuid4()
    mgr.acquire_bybit(sqlite_session, rid, environment="demo")
    mgr.release_bybit(sqlite_session, rid)
    sqlite_session.commit()
    # now acquirable again
    again = mgr.acquire_bybit(sqlite_session, uuid.uuid4(), environment="demo")
    assert again.account_id == "demo_btc"


def test_mt5_and_bybit_pools_independent(sqlite_session, cipher, bybit_accounts):
    """Reserving a Bybit account must not affect MT5 acquisition and vice versa."""
    mgr = AccountManager(cipher)
    mgr.acquire_bybit(sqlite_session, uuid.uuid4())  # reserves a bybit row
    # No MT5 rows exist → MT5 acquire raises, but bybit is unaffected.
    with pytest.raises(NoAccountsAvailable):
        mgr.acquire(sqlite_session, uuid.uuid4())


# ===== native-adapter config glue ===========================================

def test_build_bybit_client_configs_demo_linear():
    from algotrading_platform.adapters.bybit_factory import build_bybit_client_configs
    from algotrading_platform.control_plane.account_manager import AcquiredBybitAccount

    acc = AcquiredBybitAccount(
        account_id="x", environment="demo", product_type="linear",
        api_key="k", api_secret="s",
    )
    data_cfg, exec_cfg = build_bybit_client_configs(acc)
    # environment enum resolved (display name "Demo")
    assert str(data_cfg.environment) == "Demo"
    assert str(exec_cfg.environment) == "Demo"
    assert data_cfg.api_key == "k"
    assert exec_cfg.api_secret == "s"


@pytest.mark.parametrize("env,disp", [("testnet", "Testnet"), ("mainnet", "Mainnet"), ("demo", "Demo")])
def test_build_bybit_client_configs_all_envs(env, disp):
    from algotrading_platform.adapters.bybit_factory import build_bybit_client_configs
    from algotrading_platform.control_plane.account_manager import AcquiredBybitAccount

    acc = AcquiredBybitAccount(
        account_id="x", environment=env, product_type="spot",
        api_key="k", api_secret="s",
    )
    data_cfg, _ = build_bybit_client_configs(acc)
    assert str(data_cfg.environment) == disp


def test_build_bybit_client_configs_bad_env():
    from algotrading_platform.adapters.bybit_factory import build_bybit_client_configs
    from algotrading_platform.control_plane.account_manager import AcquiredBybitAccount

    acc = AcquiredBybitAccount(
        account_id="x", environment="prod", product_type="linear",
        api_key="k", api_secret="s",
    )
    with pytest.raises(ValueError):
        build_bybit_client_configs(acc)
