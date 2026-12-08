"""Чаты, люди, сообщения, правки и состояние загрузки истории.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "chats",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("participants", sa.Integer),
        sa.Column("is_bot", sa.Boolean, nullable=False),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("mode_manual", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "people",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("first_name", sa.Text),
        sa.Column("last_name", sa.Text),
        sa.Column("username", sa.Text),
        sa.Column("is_bot", sa.Boolean, nullable=False),
        sa.Column("label", sa.Text),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("label IN ('important', 'ignore')", name="people_label_check"),
    )
    op.create_table(
        "messages",
        sa.Column("chat_id", sa.BigInteger, sa.ForeignKey("chats.id"), primary_key=True),
        sa.Column("message_id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("sender_id", sa.BigInteger),
        sa.Column("date", _TS, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("reply_to", sa.BigInteger),
        sa.Column("is_outgoing", sa.Boolean, nullable=False),
        sa.Column("media_type", sa.Text),
        sa.Column(
            "media_meta",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("edited", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("deleted", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("deleted_at", _TS),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR,
            sa.Computed(
                "to_tsvector('russian', coalesce(text,''))"
                " || to_tsvector('english', coalesce(text,''))",
                persisted=True,
            ),
        ),
    )
    op.create_index("messages_tsv_idx", "messages", ["tsv"], postgresql_using="gin")
    op.create_index("messages_chat_date_idx", "messages", ["chat_id", "date"])
    op.create_index("messages_message_id_idx", "messages", ["message_id"])
    op.create_table(
        "message_edits",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("chat_id", sa.BigInteger, nullable=False),
        sa.Column("message_id", sa.BigInteger, nullable=False),
        sa.Column("old_text", sa.Text, nullable=False),
        sa.Column("edited_at", _TS, nullable=False),
    )
    op.create_table(
        "backfill_state",
        sa.Column("chat_id", sa.BigInteger, sa.ForeignKey("chats.id"), primary_key=True),
        sa.Column("oldest_message_id", sa.BigInteger),
        sa.Column("done", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("messages", sa.Integer, nullable=False, server_default="0"),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("backfill_state")
    op.drop_table("message_edits")
    op.drop_table("messages")
    op.drop_table("people")
    op.drop_table("chats")
