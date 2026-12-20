"""each book's number for a prop beside the app's, to test trusting the book's number

A second strategy, kept apart from the ratings on the same number: when a book's number for a player's stat
differs from the app's, the book's is taken as the better guess, so the app's number is too high (under) or
too low (over). One row for each prop and book holds both numbers as they last stood before the game, and the
final stat once it is known, so each book can be judged by itself. Like line_flag, it names everything in
words and links to no row that the archive moves.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-19 19:50:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "line_gap",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("app", sa.Text(), nullable=False),
        sa.Column("book", sa.Text(), nullable=False),
        sa.Column("game_id", sa.BigInteger(), nullable=False),
        sa.Column("player_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("stat_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("home_team", sa.Text(), nullable=False),
        sa.Column("away_team", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("player", sa.Text(), nullable=False),
        sa.Column("stat", sa.Text(), nullable=False),
        sa.Column("app_line", sa.Numeric(6, 2), nullable=False),
        sa.Column("book_line", sa.Numeric(6, 2), nullable=False),
        sa.Column("over_price", sa.Integer(), nullable=False),
        sa.Column("under_price", sa.Integer(), nullable=False),
        sa.Column("book_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("side", sa.Text(), nullable=True),
        sa.Column("actual_value", sa.Integer(), nullable=True),
        sa.Column("result", sa.Text(), server_default="pending", nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_line_gap")),
        sa.UniqueConstraint(
            "game_id", "player_alias_id", "stat_alias_id", "book", name="uq_line_gap_prop_book"
        ),
        sa.CheckConstraint("side IN ('over', 'under')", name=op.f("ck_line_gap_side")),
        sa.CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'push', 'same', 'void', 'not_found')",
            name=op.f("ck_line_gap_result"),
        ),
    )
    op.create_index(op.f("ix_line_gap_starts_at"), "line_gap", ["starts_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_line_gap_starts_at"), table_name="line_gap")
    op.drop_table("line_gap")
