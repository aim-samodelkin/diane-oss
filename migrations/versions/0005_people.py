"""Люди, статистика и память: счётчики личных чатов, contact_stats, карточки, запуски.

`message_meta` — дата и направление сообщений личных чатов за 12 месяцев, без текста.
`daily_reports` хранит и недельную сводку (`kind='weekly'`).

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)


def _chat_fk() -> sa.ForeignKey:
    return sa.ForeignKey("chats.id")


def _memory(name: str, key: str, fk: bool) -> None:
    key_col = (
        sa.Column(key, sa.BigInteger, _chat_fk(), primary_key=True, autoincrement=False)
        if fk
        else sa.Column(key, sa.BigInteger, primary_key=True, autoincrement=False)
    )
    op.create_table(
        name,
        key_col,
        sa.Column("card", postgresql.JSONB, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("prompt_version", sa.Text, nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("last_episode_id", sa.BigInteger, nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
    )


def upgrade() -> None:
    op.create_table(
        "message_meta",
        sa.Column("chat_id", sa.BigInteger, _chat_fk(), primary_key=True),
        sa.Column("message_id", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("date", _TS, nullable=False),
        sa.Column("is_outgoing", sa.Boolean, nullable=False),
    )
    op.create_index("message_meta_chat_date_idx", "message_meta", ["chat_id", "date"])

    op.create_table(
        "meta_backfill_state",
        sa.Column("chat_id", sa.BigInteger, _chat_fk(), primary_key=True),
        sa.Column("oldest_message_id", sa.BigInteger),
        sa.Column("done", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("messages", sa.Integer, nullable=False, server_default="0"),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "contact_stats",
        sa.Column("chat_id", sa.BigInteger, _chat_fk(), primary_key=True, autoincrement=False),
        sa.Column("msgs_7d", sa.Integer, nullable=False),
        sa.Column("msgs_30d", sa.Integer, nullable=False),
        sa.Column("msgs_prev90", sa.Integer, nullable=False),
        sa.Column("msgs_365d", sa.Integer, nullable=False),
        sa.Column("out_365d", sa.Integer, nullable=False),
        sa.Column("dialogs_365d", sa.Integer, nullable=False),
        sa.Column("median_gap_days", sa.Numeric(8, 2)),
        sa.Column("started_by_me", sa.Numeric(4, 3)),
        sa.Column("last_contact_at", _TS),
        sa.Column("last_incoming_at", _TS),
        sa.Column("last_outgoing_at", _TS),
        sa.Column("last_from_them", sa.Boolean, nullable=False),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("important_auto", sa.Boolean, nullable=False),
        sa.Column("computed_at", _TS, nullable=False),
    )

    _memory("memory_people", "person_id", fk=False)
    _memory("memory_chats", "chat_id", fk=True)

    op.create_table(
        "job_runs",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("last_slot", _TS, nullable=False),
        sa.Column("finished_at", _TS, nullable=False),
    )

    op.drop_constraint("daily_reports_kind_check", "daily_reports", type_="check")
    op.create_check_constraint(
        "daily_reports_kind_check", "daily_reports", "kind IN ('daily', 'today', 'weekly')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM daily_reports WHERE kind = 'weekly'")
    op.drop_constraint("daily_reports_kind_check", "daily_reports", type_="check")
    op.create_check_constraint(
        "daily_reports_kind_check", "daily_reports", "kind IN ('daily', 'today')"
    )
    op.drop_table("job_runs")
    op.drop_table("memory_chats")
    op.drop_table("memory_people")
    op.drop_table("contact_stats")
    op.drop_table("meta_backfill_state")
    op.drop_table("message_meta")
