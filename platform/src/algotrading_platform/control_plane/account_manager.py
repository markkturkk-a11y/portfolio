"""Atomic reservation of MT5 accounts.

In Postgres we use `SELECT ... FOR UPDATE SKIP LOCKED`. SQLite doesn't support it,
but we only use it in tests with a single transaction — no race occurs.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from algotrading_platform.control_plane.creds import CredsCipher
from algotrading_platform.persistence.models import BybitAccount, Mt5Account


class NoAccountsAvailable(Exception):
    pass


@dataclass
class AcquiredAccount:
    account_id: str
    terminal_host: str
    terminal_port: int
    login: str
    password: str
    server: str | None


@dataclass
class AcquiredBybitAccount:
    account_id: str
    environment: str       # testnet | demo | mainnet
    product_type: str      # spot | linear | inverse | option
    api_key: str
    api_secret: str


class AccountManager:
    def __init__(self, cipher: CredsCipher):
        self._cipher = cipher

    def acquire(self, session: Session, run_id: uuid.UUID) -> AcquiredAccount:
        stmt = (
            select(Mt5Account)
            .where(Mt5Account.reserved_by_run.is_(None))
            .order_by(Mt5Account.account_id)
            .limit(1)
        )
        if session.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        row = session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise NoAccountsAvailable("no free MT5 accounts")
        row.reserved_by_run = run_id
        row.reserved_at = datetime.now(UTC)
        session.flush()
        return AcquiredAccount(
            account_id=row.account_id,
            terminal_host=row.terminal_host or "",
            terminal_port=row.terminal_port or 8001,
            login=self._cipher.decrypt(row.login_enc) if row.login_enc else "",
            password=self._cipher.decrypt(row.password_enc) if row.password_enc else "",
            server=row.server,
        )

    def get_for_run(self, session: Session, run_id: uuid.UUID) -> AcquiredAccount | None:
        row = session.execute(
            select(Mt5Account).where(Mt5Account.reserved_by_run == run_id)
        ).scalar_one_or_none()
        if row is None:
            return None
        return AcquiredAccount(
            account_id=row.account_id,
            terminal_host=row.terminal_host or "",
            terminal_port=row.terminal_port or 8001,
            login=self._cipher.decrypt(row.login_enc) if row.login_enc else "",
            password=self._cipher.decrypt(row.password_enc) if row.password_enc else "",
            server=row.server,
        )

    def release(self, session: Session, run_id: uuid.UUID) -> None:
        session.execute(
            update(Mt5Account)
            .where(Mt5Account.reserved_by_run == run_id)
            .values(reserved_by_run=None, reserved_at=None)
        )

    # ----- Bybit (crypto) --------------------------------------------------
    def _to_bybit(self, row: BybitAccount) -> AcquiredBybitAccount:
        return AcquiredBybitAccount(
            account_id=row.account_id,
            environment=row.environment,
            product_type=row.product_type,
            api_key=self._cipher.decrypt(row.api_key_enc) if row.api_key_enc else "",
            api_secret=self._cipher.decrypt(row.api_secret_enc) if row.api_secret_enc else "",
        )

    def acquire_bybit(
        self, session: Session, run_id: uuid.UUID, *, environment: str | None = None
    ) -> AcquiredBybitAccount:
        """Reserve a free Bybit account, optionally constrained to an environment
        (``testnet`` | ``demo`` | ``mainnet``)."""
        stmt = (
            select(BybitAccount)
            .where(BybitAccount.reserved_by_run.is_(None))
            .order_by(BybitAccount.account_id)
            .limit(1)
        )
        if environment is not None:
            stmt = stmt.where(BybitAccount.environment == environment)
        if session.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        row = session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise NoAccountsAvailable(
                "no free Bybit accounts"
                + (f" for environment={environment}" if environment else "")
            )
        row.reserved_by_run = run_id
        row.reserved_at = datetime.now(UTC)
        session.flush()
        return self._to_bybit(row)

    def get_bybit_for_run(
        self, session: Session, run_id: uuid.UUID
    ) -> AcquiredBybitAccount | None:
        row = session.execute(
            select(BybitAccount).where(BybitAccount.reserved_by_run == run_id)
        ).scalar_one_or_none()
        return self._to_bybit(row) if row is not None else None

    def release_bybit(self, session: Session, run_id: uuid.UUID) -> None:
        session.execute(
            update(BybitAccount)
            .where(BybitAccount.reserved_by_run == run_id)
            .values(reserved_by_run=None, reserved_at=None)
        )
