"""Initial schema

Revision ID: 0001
Revises:
Create Date: 2026-04-28
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "runs",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("config_yaml", postgresql.JSONB(), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("strategy_name", sa.String(200), nullable=False),
        sa.Column("strategy_sha", sa.String(64)),
        sa.Column("ml_weights_uri", sa.String(500)),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("timeframes", postgresql.ARRAY(sa.String())),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("mt5_account_id", sa.String(50)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(30), nullable=False, server_default="starting"),
        sa.Column("stop_reason", sa.String(50)),
        sa.Column("starting_balance", sa.Numeric(18, 4)),
        sa.Column("ending_balance", sa.Numeric(18, 4)),
        sa.Column("metrics", postgresql.JSONB()),
    )
    op.create_index("ix_runs_status", "runs", ["status"])
    op.create_index("ix_runs_config_hash", "runs", ["config_hash"])

    op.create_table(
        "predictions",
        sa.Column("prediction_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bar_ts", sa.DateTime(timezone=True)),
        sa.Column("features", postgresql.JSONB()),
        sa.Column("output", postgresql.JSONB()),
        sa.Column("decision", sa.String(20)),
        sa.Column("chart_s3_url", sa.String(500)),
        sa.Column("predictor_name", sa.String(200)),
        sa.Column("predictor_version", sa.String(50)),
        sa.Column("weights_uri", sa.String(500)),
        sa.Column("weights_sha256", sa.String(64)),
        sa.Column("inference_seed", sa.BigInteger()),
        sa.Column("framework_versions", postgresql.JSONB()),
        sa.Column("debug_artifacts_s3_url", sa.String(500)),
        sa.Column("debug_summary", postgresql.JSONB()),
    )
    op.create_index("ix_predictions_run_ts", "predictions", ["run_id", "ts"])
    op.create_index("ix_predictions_predictor", "predictions", ["predictor_name", "predictor_version"])

    op.create_table(
        "orders",
        sa.Column("order_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("prediction_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("predictions.prediction_id")),
        sa.Column("mt5_ticket", sa.BigInteger()),
        sa.Column("side", sa.String(10), nullable=False),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("qty", sa.Numeric(18, 6), nullable=False),
        sa.Column("entry_price", sa.Numeric(18, 6)),
        sa.Column("sl", sa.Numeric(18, 6)),
        sa.Column("tp", sa.Numeric(18, 6)),
        sa.Column("opened_at", sa.DateTime(timezone=True)),
        sa.Column("chart_s3_url", sa.String(500)),
    )
    op.create_index("ix_orders_run_opened", "orders", ["run_id", "opened_at"])
    op.create_index("ix_orders_ticket", "orders", ["mt5_ticket"])

    op.create_table(
        "closes",
        sa.Column("close_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exit_price", sa.Numeric(18, 6)),
        sa.Column("pnl_usd", sa.Numeric(18, 4)),
        sa.Column("pnl_pips", sa.Numeric(10, 2)),
        sa.Column("reason", sa.String(20), nullable=False),
        sa.Column("chart_s3_url", sa.String(500)),
    )
    op.create_index("ix_closes_run_closed", "closes", ["run_id", "closed_at"])

    op.create_table(
        "wfa_windows",
        sa.Column("window_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("train_start", sa.DateTime(timezone=True)),
        sa.Column("train_end", sa.DateTime(timezone=True)),
        sa.Column("test_start", sa.DateTime(timezone=True)),
        sa.Column("test_end", sa.DateTime(timezone=True)),
        sa.Column("train_metrics", postgresql.JSONB()),
        sa.Column("test_metrics", postgresql.JSONB()),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_tg_id", sa.BigInteger()),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("payload", postgresql.JSONB()),
    )

    op.create_table(
        "mt5_accounts",
        sa.Column("account_id", sa.String(50), primary_key=True),
        sa.Column("terminal_path", sa.String(500), nullable=False),
        sa.Column("server", sa.String(100), nullable=False),
        sa.Column("reserved_by_run", postgresql.UUID(as_uuid=True), sa.ForeignKey("runs.run_id")),
        sa.Column("reserved_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_table("mt5_accounts")
    op.drop_table("audit_log")
    op.drop_table("wfa_windows")
    op.drop_index("ix_closes_run_closed", table_name="closes")
    op.drop_table("closes")
    op.drop_index("ix_orders_ticket", table_name="orders")
    op.drop_index("ix_orders_run_opened", table_name="orders")
    op.drop_table("orders")
    op.drop_index("ix_predictions_predictor", table_name="predictions")
    op.drop_index("ix_predictions_run_ts", table_name="predictions")
    op.drop_table("predictions")
    op.drop_index("ix_runs_config_hash", table_name="runs")
    op.drop_index("ix_runs_status", table_name="runs")
    op.drop_table("runs")
