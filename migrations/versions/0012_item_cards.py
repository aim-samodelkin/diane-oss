"""Пояснение к делу для владельца и время проверки переписки."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("items", sa.Column("explanation", JSONB(none_as_null=True)))
    op.add_column("items", sa.Column("card_checked_at", sa.DateTime(timezone=True)))
    op.add_column("items", sa.Column("card_retry_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("items", "card_retry_at")
    op.drop_column("items", "card_checked_at")
    op.drop_column("items", "explanation")
