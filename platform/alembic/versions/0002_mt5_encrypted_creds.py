"""mt5_accounts: encrypted creds + host/port

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-24
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mt5_accounts", sa.Column("terminal_host", sa.String(100), nullable=True))
    op.add_column("mt5_accounts", sa.Column("terminal_port", sa.Integer(), nullable=True))
    op.add_column("mt5_accounts", sa.Column("login_enc", sa.LargeBinary(), nullable=True))
    op.add_column("mt5_accounts", sa.Column("password_enc", sa.LargeBinary(), nullable=True))
    op.alter_column("mt5_accounts", "terminal_path", existing_type=sa.String(500), nullable=True)
    op.alter_column("mt5_accounts", "server", existing_type=sa.String(100), nullable=True)


def downgrade() -> None:
    op.alter_column("mt5_accounts", "server", existing_type=sa.String(100), nullable=False)
    op.alter_column("mt5_accounts", "terminal_path", existing_type=sa.String(500), nullable=False)
    op.drop_column("mt5_accounts", "password_enc")
    op.drop_column("mt5_accounts", "login_enc")
    op.drop_column("mt5_accounts", "terminal_port")
    op.drop_column("mt5_accounts", "terminal_host")
