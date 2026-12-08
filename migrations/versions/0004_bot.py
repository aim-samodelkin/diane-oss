"""Бот и итог дня: обратная связь, итоги, heartbeat, инциденты.

Индекс дедупликации пунктов теперь учитывает отложенные: пока пункт отложен,
модель не заводит такой же новый.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "feedback",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("target_type", sa.Text, nullable=False),
        sa.Column("target_id", sa.BigInteger, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("snooze_days", sa.Integer),
        sa.CheckConstraint(
            "target_type IN ('item', 'episode', 'report')", name="feedback_target_check"
        ),
        sa.CheckConstraint(
            "kind IN ('done', 'cancel', 'snooze', 'wrong', 'undo')", name="feedback_kind_check"
        ),
    )
    op.create_index("feedback_target_idx", "feedback", ["target_type", "target_id"])

    op.create_table(
        "daily_reports",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("window_start", _TS, nullable=False),
        sa.Column("window_end", _TS, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column(
            "item_ids", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("model", sa.Text),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", _TS),
        sa.Column("message_id", sa.BigInteger),
        sa.Column("send_attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_attempt_at", _TS),
        sa.CheckConstraint("kind IN ('daily', 'today')", name="daily_reports_kind_check"),
    )
    op.create_index("daily_reports_kind_end_idx", "daily_reports", ["kind", "window_end"])

    op.create_table(
        "heartbeats",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("at", _TS, nullable=False),
        sa.Column(
            "detail", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
    )

    op.create_table(
        "ops_incidents",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("opened_at", _TS, nullable=False),
        sa.Column("resolved_at", _TS),
        sa.Column("detail", sa.Text),
        sa.Column("notified", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("resolved_notified", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "ops_incidents_open_uq",
        "ops_incidents",
        ["key"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )

    op.drop_index("items_open_dedup_uq", table_name="items")
    op.create_index(
        "items_open_dedup_uq",
        "items",
        ["chat_id", "type", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('open', 'snoozed')"),
    )


def downgrade() -> None:
    op.drop_index("items_open_dedup_uq", table_name="items")
    op.create_index(
        "items_open_dedup_uq",
        "items",
        ["chat_id", "type", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.drop_table("ops_incidents")
    op.drop_table("heartbeats")
    op.drop_table("daily_reports")
    op.drop_table("feedback")
