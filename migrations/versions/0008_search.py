"""Поиск, вопросы и черновики: векторы эпизодов и сообщений, источник и напоминание пункта.

`episode_embeddings`, `message_embeddings` — векторы 384 измерений (pgvector), индекс HNSW
по косинусу. `items.source` — разбор или пересылка, `remind_at`/`reminded_at` —
напоминание. `feedback.kind` — плюс `bad_draft`.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_DIM = 384
# Виды после 0006 (сигналы днём): к ним добавляем `bad_draft`.
_KINDS = "'done', 'cancel', 'snooze', 'wrong', 'undo', 'important', 'not_important'"


def _hnsw(table: str) -> None:
    op.create_index(
        f"{table}_hnsw_idx",
        table,
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def upgrade() -> None:
    op.create_table(
        "episode_embeddings",
        sa.Column(
            "episode_id",
            sa.BigInteger,
            sa.ForeignKey("episodes.id", ondelete="CASCADE"),
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("with_summary", sa.Boolean, nullable=False),
        sa.Column("message_count", sa.Integer, nullable=False),
        sa.Column("embedding", Vector(_DIM), nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
    )
    _hnsw("episode_embeddings")

    op.create_table(
        "message_embeddings",
        sa.Column("chat_id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("message_id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("text_hash", sa.Text, nullable=False),
        sa.Column("embedding", Vector(_DIM), nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["chat_id", "message_id"],
            ["messages.chat_id", "messages.message_id"],
            ondelete="CASCADE",
        ),
    )
    _hnsw("message_embeddings")

    op.add_column("items", sa.Column("source", sa.Text, nullable=False, server_default="analysis"))
    op.create_check_constraint("items_source_check", "items", "source IN ('analysis', 'forward')")
    op.add_column("items", sa.Column("remind_at", _TS))
    op.add_column("items", sa.Column("reminded_at", _TS))
    op.create_index(
        "items_remind_idx",
        "items",
        ["remind_at"],
        postgresql_where=sa.text("reminded_at IS NULL AND remind_at IS NOT NULL"),
    )

    op.drop_constraint("feedback_kind_check", "feedback", type_="check")
    op.create_check_constraint(
        "feedback_kind_check", "feedback", f"kind IN ({_KINDS}, 'bad_draft')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM feedback WHERE kind = 'bad_draft'")
    op.drop_constraint("feedback_kind_check", "feedback", type_="check")
    op.create_check_constraint("feedback_kind_check", "feedback", f"kind IN ({_KINDS})")
    op.drop_index("items_remind_idx", table_name="items")
    op.drop_column("items", "reminded_at")
    op.drop_column("items", "remind_at")
    op.drop_constraint("items_source_check", "items", type_="check")
    op.drop_column("items", "source")
    op.drop_table("message_embeddings")
    op.drop_table("episode_embeddings")
