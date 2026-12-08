"""Нейтральная метка ручного закрытия пункта.

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE items SET closed_by = 'owner' WHERE closed_by = 'sam'")


def downgrade() -> None:
    op.execute("UPDATE items SET closed_by = 'sam' WHERE closed_by = 'owner'")
