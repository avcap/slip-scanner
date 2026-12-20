"""the gap log keeps one row for each scan, and the points difference

Each prop and book now has a row for each scan: the collector's early and late pulls, and `last`, the
numbers as they last stood before the game, which is what every row was until now. `difference` is the
book's number minus the app's, in points. Founder, 2026-12-20.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-20 20:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("line_gap", sa.Column("scan", sa.Text(), server_default="last", nullable=False))
    op.add_column("line_gap", sa.Column("difference", sa.Numeric(6, 2), nullable=True))
    op.execute("UPDATE line_gap SET difference = book_line - app_line")
    op.alter_column("line_gap", "difference", nullable=False)
    op.drop_constraint("uq_line_gap_prop_book", "line_gap", type_="unique")
    op.create_unique_constraint(
        "uq_line_gap_prop_book_scan",
        "line_gap",
        ["game_id", "player_alias_id", "stat_alias_id", "book", "scan"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_line_gap_prop_book_scan", "line_gap", type_="unique")
    op.execute("DELETE FROM line_gap WHERE scan <> 'last'")
    op.create_unique_constraint(
        "uq_line_gap_prop_book", "line_gap", ["game_id", "player_alias_id", "stat_alias_id", "book"]
    )
    op.drop_column("line_gap", "difference")
    op.drop_column("line_gap", "scan")
