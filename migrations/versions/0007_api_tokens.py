"""API для агентов: токены (хеш) и журнал обращений без текстов.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("token_hash", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False, server_default="read"),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", _TS),
        sa.Column("revoked_at", _TS),
        sa.CheckConstraint("scope IN ('read')", name="api_tokens_scope_check"),
        sa.UniqueConstraint("name", name="api_tokens_name_uq"),
        sa.UniqueConstraint("token_hash", name="api_tokens_hash_uq"),
    )
    op.create_table(
        "api_requests",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("token_id", sa.BigInteger, sa.ForeignKey("api_tokens.id"), nullable=False),
        sa.Column("at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("method", sa.Text, nullable=False),
        sa.Column("route", sa.Text, nullable=False),
        sa.Column("status", sa.Integer, nullable=False),
        sa.Column("duration_ms", sa.Integer, nullable=False),
    )
    op.create_index("api_requests_token_at_idx", "api_requests", ["token_id", "at"])


def downgrade() -> None:
    op.drop_table("api_requests")
    op.drop_table("api_tokens")
