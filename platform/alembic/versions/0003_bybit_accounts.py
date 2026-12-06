"""bybit_accounts: encrypted API creds + environment (testnet/demo/mainnet)

Revision ID: 0003
Revises: 0002
Create Date: 2026-06-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bybit_accounts",
        sa.Column("account_id", sa.String(50), primary_key=True),
        sa.Column("environment", sa.String(10), nullable=False, server_default="demo"),
        sa.Column("product_type", sa.String(10), nullable=False, server_default="linear"),
        sa.Column("api_key_enc", sa.LargeBinary(), nullable=True),
        sa.Column("api_secret_enc", sa.LargeBinary(), nullable=True),
        sa.Column(
            "reserved_by_run",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runs.run_id"),
            nullable=True,
        ),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("bybit_accounts")
