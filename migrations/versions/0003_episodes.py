"""Эпизоды, пункты и учёт вызовов модели.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "episodes",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("chat_id", sa.BigInteger, sa.ForeignKey("chats.id"), nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("start_at", _TS, nullable=False),
        sa.Column("end_at", _TS, nullable=False),
        sa.Column("first_message_id", sa.BigInteger, nullable=False),
        sa.Column("last_message_id", sa.BigInteger, nullable=False),
        sa.Column("message_count", sa.Integer, nullable=False),
        sa.Column("char_count", sa.Integer, nullable=False),
        sa.Column("parent_id", sa.BigInteger, sa.ForeignKey("episodes.id")),
        sa.Column("summary", sa.Text),
        sa.Column(
            "topics", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "entities", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("importance", sa.SmallInteger),
        sa.Column("importance_model", sa.SmallInteger),
        sa.Column("importance_reason", sa.Text),
        sa.Column("skip_reason", sa.Text),
        sa.Column("model", sa.Text),
        sa.Column("prompt_version", sa.Text),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("analyzed_at", _TS),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('open', 'closed', 'analyzed', 'skipped', 'failed')",
            name="episodes_status_check",
        ),
        sa.CheckConstraint(
            "importance IS NULL OR importance BETWEEN 0 AND 3", name="episodes_importance_check"
        ),
    )
    op.create_index("episodes_chat_end_idx", "episodes", ["chat_id", "end_at"])
    op.create_index("episodes_status_end_idx", "episodes", ["status", "end_at"])

    op.add_column(
        "messages",
        sa.Column("episode_id", sa.BigInteger, sa.ForeignKey("episodes.id", ondelete="SET NULL")),
    )
    op.create_index("messages_episode_idx", "messages", ["episode_id"])

    op.create_table(
        "items",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("chat_id", sa.BigInteger, sa.ForeignKey("chats.id"), nullable=False),
        sa.Column("episode_id", sa.BigInteger, sa.ForeignKey("episodes.id"), nullable=False),
        sa.Column("source_message_id", sa.BigInteger),
        sa.Column("person_id", sa.BigInteger),
        sa.Column("due_date", sa.Date),
        sa.Column("due_text", sa.Text),
        sa.Column("status", sa.Text, nullable=False, server_default="open"),
        sa.Column("snoozed_until", _TS),
        sa.Column("dedup_key", sa.Text, nullable=False),
        sa.Column("last_seen_episode_id", sa.BigInteger, sa.ForeignKey("episodes.id")),
        sa.Column("suggested_done_episode_id", sa.BigInteger, sa.ForeignKey("episodes.id")),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("closed_at", _TS),
        sa.Column("closed_by", sa.Text),
        sa.CheckConstraint(
            "type IN ('promise_mine', 'promise_theirs', 'request_to_me', 'question_to_me',"
            " 'decision', 'deadline')",
            name="items_type_check",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'done', 'cancelled', 'snoozed')", name="items_status_check"
        ),
    )
    op.create_index("items_status_type_idx", "items", ["status", "type"])
    op.create_index("items_chat_status_idx", "items", ["chat_id", "status"])
    op.create_index(
        "items_open_dedup_uq",
        "items",
        ["chat_id", "type", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )

    op.create_table(
        "llm_calls",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("task", sa.Text, nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("episode_id", sa.BigInteger),
        sa.Column("prompt_tokens", sa.Integer, nullable=False),
        sa.Column("completion_tokens", sa.Integer, nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("duration_ms", sa.Integer, nullable=False),
        sa.Column("ok", sa.Boolean, nullable=False),
        sa.Column("error", sa.Text),
    )
    op.create_index("llm_calls_created_idx", "llm_calls", ["created_at"])


def downgrade() -> None:
    op.drop_table("llm_calls")
    op.drop_table("items")
    op.drop_index("messages_episode_idx", table_name="messages")
    op.drop_column("messages", "episode_id")
    op.drop_table("episodes")
