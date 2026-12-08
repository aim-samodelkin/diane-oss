"""Сигналы днём: таблица `alerts`, обратная связь на сигнал в `feedback`.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_STATUSES = "'pending', 'sent', 'over_limit', 'duplicate', 'dropped', 'expired', 'failed'"


def _feedback_checks(targets: str, kinds: str) -> None:
    op.drop_constraint("feedback_target_check", "feedback", type_="check")
    op.drop_constraint("feedback_kind_check", "feedback", type_="check")
    op.create_check_constraint("feedback_target_check", "feedback", f"target_type IN ({targets})")
    op.create_check_constraint("feedback_kind_check", "feedback", f"kind IN ({kinds})")


def upgrade() -> None:
    op.create_table(
        "alerts",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("episode_id", sa.BigInteger, sa.ForeignKey("episodes.id"), nullable=False),
        sa.Column("chat_id", sa.BigInteger, sa.ForeignKey("chats.id"), nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column(
            "item_ids", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("end_at", _TS, nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", _TS),
        sa.Column("message_id", sa.BigInteger),
        sa.Column("send_attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("reaction", sa.Text),
        sa.CheckConstraint(f"status IN ({_STATUSES})", name="alerts_status_check"),
        sa.CheckConstraint(
            "reaction IS NULL OR reaction IN ('important', 'not_important')",
            name="alerts_reaction_check",
        ),
        sa.UniqueConstraint("episode_id", name="alerts_episode_uq"),
    )
    op.create_index("alerts_status_sent_idx", "alerts", ["status", "sent_at"])
    _feedback_checks(
        "'item', 'episode', 'report', 'alert'",
        "'done', 'cancel', 'snooze', 'wrong', 'undo', 'important', 'not_important'",
    )


def downgrade() -> None:
    op.execute("DELETE FROM feedback WHERE target_type = 'alert'")
    _feedback_checks("'item', 'episode', 'report'", "'done', 'cancel', 'snooze', 'wrong', 'undo'")
    op.drop_table("alerts")
