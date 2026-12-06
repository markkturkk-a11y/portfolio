"""SQLAlchemy 2.0 declarative models. Used both by Postgres (live) and SQLite (research).

For SQLite (research), we use TEXT columns to store JSON-serialized dicts; Postgres uses
JSONB. The JsonField TypeDecorator below abstracts this.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    TypeDecorator,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class JsonField(TypeDecorator):
    """JSONB on Postgres, JSON-encoded TEXT on SQLite."""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value: Any, dialect) -> Any:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value
        return json.dumps(value, default=str)

    def process_result_value(self, value: Any, dialect) -> Any:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value
        return json.loads(value)


class StrArray(TypeDecorator):
    """text[] on Postgres, JSON-encoded TEXT on SQLite."""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(ARRAY(String()))
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            return list(value)
        return json.dumps(list(value))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            return list(value)
        return json.loads(value)


class UuidPK(TypeDecorator):
    """UUID PK: native uuid on Postgres, 36-char string on SQLite."""

    impl = String(36)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=True))
        return dialect.type_descriptor(String(36))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "postgresql":
            return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
        return str(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _new_uuid() -> uuid.UUID:
    return uuid.uuid4()


class Base(DeclarativeBase):
    pass


class Run(Base):
    __tablename__ = "runs"

    run_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), primary_key=True, default=_new_uuid)
    config_yaml: Mapped[dict] = mapped_column(JsonField(), nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    strategy_name: Mapped[str] = mapped_column(String(200), nullable=False)
    strategy_sha: Mapped[str | None] = mapped_column(String(64))
    ml_weights_uri: Mapped[str | None] = mapped_column(String(500))

    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    timeframes: Mapped[list[str]] = mapped_column(StrArray())
    mode: Mapped[str] = mapped_column(String(20), nullable=False)  # backtest | live
    mt5_account_id: Mapped[str | None] = mapped_column(String(50))

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[str] = mapped_column(String(30), nullable=False, default="starting", index=True)
    stop_reason: Mapped[str | None] = mapped_column(String(50))

    starting_balance: Mapped[float | None] = mapped_column(Numeric(18, 4))
    ending_balance: Mapped[float | None] = mapped_column(Numeric(18, 4))
    metrics: Mapped[dict | None] = mapped_column(JsonField())

    predictions: Mapped[list[Prediction]] = relationship(back_populates="run", cascade="all, delete-orphan")
    orders: Mapped[list[Order]] = relationship(back_populates="run", cascade="all, delete-orphan")
    closes: Mapped[list[Close]] = relationship(back_populates="run", cascade="all, delete-orphan")
    wfa_windows: Mapped[list[WfaWindow]] = relationship(back_populates="run", cascade="all, delete-orphan")


class Prediction(Base):
    __tablename__ = "predictions"

    prediction_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), primary_key=True, default=_new_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    bar_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    features: Mapped[dict | None] = mapped_column(JsonField())
    output: Mapped[dict | None] = mapped_column(JsonField())
    decision: Mapped[str | None] = mapped_column(String(20))  # buy/sell/skip
    chart_s3_url: Mapped[str | None] = mapped_column(String(500))

    # ML debug
    predictor_name: Mapped[str | None] = mapped_column(String(200))
    predictor_version: Mapped[str | None] = mapped_column(String(50))
    weights_uri: Mapped[str | None] = mapped_column(String(500))
    weights_sha256: Mapped[str | None] = mapped_column(String(64))
    inference_seed: Mapped[int | None] = mapped_column(BigInteger())
    framework_versions: Mapped[dict | None] = mapped_column(JsonField())
    debug_artifacts_s3_url: Mapped[str | None] = mapped_column(String(500))
    debug_summary: Mapped[dict | None] = mapped_column(JsonField())

    run: Mapped[Run] = relationship(back_populates="predictions")
    orders: Mapped[list[Order]] = relationship(back_populates="prediction")

    __table_args__ = (
        Index("ix_predictions_run_ts", "run_id", "ts"),
        Index("ix_predictions_predictor", "predictor_name", "predictor_version"),
    )


class Order(Base):
    __tablename__ = "orders"

    order_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), primary_key=True, default=_new_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False)
    prediction_id: Mapped[uuid.UUID | None] = mapped_column(UuidPK(), ForeignKey("predictions.prediction_id"))

    mt5_ticket: Mapped[int | None] = mapped_column(BigInteger())
    side: Mapped[str] = mapped_column(String(10), nullable=False)  # buy | sell
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    qty: Mapped[float] = mapped_column(Numeric(18, 6), nullable=False)
    entry_price: Mapped[float | None] = mapped_column(Numeric(18, 6))
    sl: Mapped[float | None] = mapped_column(Numeric(18, 6))
    tp: Mapped[float | None] = mapped_column(Numeric(18, 6))
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    chart_s3_url: Mapped[str | None] = mapped_column(String(500))

    run: Mapped[Run] = relationship(back_populates="orders")
    prediction: Mapped[Prediction | None] = relationship(back_populates="orders")
    closes: Mapped[list[Close]] = relationship(back_populates="order")

    __table_args__ = (
        Index("ix_orders_run_opened", "run_id", "opened_at"),
        Index("ix_orders_ticket", "mt5_ticket"),
    )


class Close(Base):
    __tablename__ = "closes"

    close_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), primary_key=True, default=_new_uuid)
    order_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False)

    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    exit_price: Mapped[float | None] = mapped_column(Numeric(18, 6))
    pnl_usd: Mapped[float | None] = mapped_column(Numeric(18, 4))
    pnl_pips: Mapped[float | None] = mapped_column(Numeric(10, 2))
    reason: Mapped[str] = mapped_column(String(20), nullable=False)  # sl/tp/manual/session_end
    chart_s3_url: Mapped[str | None] = mapped_column(String(500))

    order: Mapped[Order] = relationship(back_populates="closes")
    run: Mapped[Run] = relationship(back_populates="closes")

    __table_args__ = (Index("ix_closes_run_closed", "run_id", "closed_at"),)


class WfaWindow(Base):
    __tablename__ = "wfa_windows"

    window_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), primary_key=True, default=_new_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(UuidPK(), ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False)
    train_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    train_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    test_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    test_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    train_metrics: Mapped[dict | None] = mapped_column(JsonField())
    test_metrics: Mapped[dict | None] = mapped_column(JsonField())

    run: Mapped[Run] = relationship(back_populates="wfa_windows")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_tg_id: Mapped[int | None] = mapped_column(BigInteger())
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JsonField())


class Mt5Account(Base):
    __tablename__ = "mt5_accounts"

    account_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    # legacy (Windows portable terminals path) — nullable, not used in the Docker setup
    terminal_path: Mapped[str | None] = mapped_column(String(500))
    server: Mapped[str | None] = mapped_column(String(100))
    # Docker/RPyC
    terminal_host: Mapped[str | None] = mapped_column(String(100))
    terminal_port: Mapped[int | None] = mapped_column(Integer())
    # Fernet-encrypted creds
    login_enc: Mapped[bytes | None] = mapped_column(LargeBinary())
    password_enc: Mapped[bytes | None] = mapped_column(LargeBinary())
    reserved_by_run: Mapped[uuid.UUID | None] = mapped_column(UuidPK(), ForeignKey("runs.run_id"))
    reserved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BybitAccount(Base):
    """Bybit exchange account (crypto). Same reserve-by-run model as Mt5Account.

    ``environment`` selects the Bybit network: ``testnet`` (separate sandbox),
    ``demo`` (simulated funds on mainnet infra), or ``mainnet`` (real funds).
    Promoting demo → real is just inserting a ``mainnet`` row — no code change.
    """

    __tablename__ = "bybit_accounts"

    account_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    environment: Mapped[str] = mapped_column(String(10), nullable=False, default="demo")
    product_type: Mapped[str] = mapped_column(String(10), nullable=False, default="linear")
    # Fernet-encrypted API creds
    api_key_enc: Mapped[bytes | None] = mapped_column(LargeBinary())
    api_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary())
    reserved_by_run: Mapped[uuid.UUID | None] = mapped_column(UuidPK(), ForeignKey("runs.run_id"))
    reserved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
