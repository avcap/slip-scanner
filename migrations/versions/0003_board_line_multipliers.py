"""board line multipliers

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16 23:45:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for side in ("over", "under"):
        op.add_column("board_line", sa.Column(f"{side}_multiplier", sa.Numeric(6, 3), nullable=True))
        op.create_check_constraint(
            op.f(f"ck_board_line_{side}_multiplier"), "board_line", f"{side}_multiplier > 0"
        )


def downgrade() -> None:
    op.drop_column("board_line", "under_multiplier")
    op.drop_column("board_line", "over_multiplier")
