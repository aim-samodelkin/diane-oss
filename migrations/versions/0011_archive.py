"""Архив и закреплённые дела. Архивные пункты разбора участвуют в поиске повторов."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUSES = "'open', 'done', 'cancelled', 'snoozed'"
_KINDS = "'done', 'cancel', 'snooze', 'wrong', 'undo', 'important', 'not_important', 'bad_draft'"
_ACTIVE = "status IN ('open', 'snoozed')"


def _constraints(archive: bool) -> None:
    statuses = _STATUSES + (", 'archived'" if archive else "")
    kinds = _KINDS + (", 'archive'" if archive else "")
    where = _ACTIVE + (" OR (status='archived' AND source='analysis')" if archive else "")
    op.drop_constraint("items_status_check", "items", type_="check")
    op.create_check_constraint("items_status_check", "items", f"status IN ({statuses})")
    op.drop_constraint("feedback_kind_check", "feedback", type_="check")
    op.create_check_constraint("feedback_kind_check", "feedback", f"kind IN ({kinds})")
    op.drop_index("items_open_dedup_uq", table_name="items")
    op.create_index(
        "items_open_dedup_uq",
        "items",
        ["chat_id", "type", "dedup_key"],
        unique=True,
        postgresql_where=sa.text(where),
    )


def upgrade() -> None:
    op.add_column(
        "items", sa.Column("in_focus", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    _constraints(True)


def downgrade() -> None:
    # Не удаляем историю ручных действий. Ограничение предыдущей версии
    # остановит откат в одной транзакции, если уже есть отзывы archive.
    op.execute("UPDATE items SET status='open' WHERE status='archived'")
    _constraints(False)
    op.drop_column("items", "in_focus")
