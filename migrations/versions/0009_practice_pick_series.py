"""app picks rated from a book read in sync with another

A book that is read the moment another book puts out a new price is rated as a series of its own, so the
practice log can compare prices from the same moment. Such a rating can have the same line and price as an
ordinary one, so the series is part of what makes a row.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19 15:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEY = ["board_line_id", "fair_snapshot_id", "fair_captured_at", "side"]


def upgrade() -> None:
    op.add_column("practice_pick", sa.Column("series", sa.Text(), server_default="normal", nullable=False))
    op.create_check_constraint("series", "practice_pick", "series IN ('normal', 'synced')")
    op.drop_constraint("uq_practice_pick_line_side", "practice_pick", type_="unique")
    op.create_unique_constraint("uq_practice_pick_line_side", "practice_pick", [*KEY, "series"])


def downgrade() -> None:
    # A placed slip's legs only ever point at ordinary ratings.
    op.execute("DELETE FROM practice_pick WHERE series <> 'normal'")
    op.drop_constraint("uq_practice_pick_line_side", "practice_pick", type_="unique")
    op.create_unique_constraint("uq_practice_pick_line_side", "practice_pick", KEY)
    op.drop_constraint(op.f("ck_practice_pick_series"), "practice_pick", type_="check")
    op.drop_column("practice_pick", "series")
