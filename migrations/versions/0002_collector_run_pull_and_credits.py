"""collector run pull and credits

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16 13:05:22.436464
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("collector_run", sa.Column("pull", sa.Text(), nullable=False))
    op.add_column(
        "collector_run", sa.Column("credits_used", sa.Integer(), server_default="0", nullable=False)
    )


def downgrade() -> None:
    op.drop_column("collector_run", "credits_used")
    op.drop_column("collector_run", "pull")
