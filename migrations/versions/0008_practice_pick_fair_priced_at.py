"""when the fair book made the price of an app pick

A price is saved only when it changes, so the saved price cannot say how old the book's own copy was each
time it rated a pick. Pinnacle's free copy can be 15 minutes old. Rows from before this have none.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-19 13:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("practice_pick", sa.Column("fair_priced_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("practice_pick", "fair_priced_at")
