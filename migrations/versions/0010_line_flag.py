"""flagged legs, and whether the app moved toward them afterwards

A leg is flagged the first time a fair book rates it at the minimum value or more before its game, whether or
not a slip was placed. The row keeps what the app did with that line afterwards and how the leg came out, so
the practice log can say how often the app followed the fair book. It names the game, player and stat in
words and holds no link to the rows it was made from: those are moved to the archive after a while.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-19 18:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "line_flag",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("app", sa.Text(), nullable=False),
        sa.Column("game_id", sa.BigInteger(), nullable=False),
        sa.Column("player_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("stat_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("game", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("player", sa.Text(), nullable=False),
        sa.Column("stat", sa.Text(), nullable=False),
        sa.Column("line", sa.Numeric(6, 2), nullable=False),
        sa.Column("multiplier", sa.Numeric(6, 3), nullable=True),
        sa.Column("flagged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pinnacle_edge", sa.Float(), nullable=True),
        sa.Column("fanduel_edge", sa.Float(), nullable=True),
        sa.Column("mark", sa.Text(), nullable=False),
        sa.Column("moved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("moved_line", sa.Numeric(6, 2), nullable=True),
        sa.Column("moved_multiplier", sa.Numeric(6, 3), nullable=True),
        sa.Column("result", sa.Text(), server_default="pending", nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_line_flag")),
        sa.UniqueConstraint("game_id", "player_alias_id", "stat_alias_id", "side", name="uq_line_flag_leg"),
        sa.CheckConstraint("side IN ('over', 'under')", name=op.f("ck_line_flag_side")),
        sa.CheckConstraint("mark IN ('green', 'red', 'flat')", name=op.f("ck_line_flag_mark")),
        sa.CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'push', 'void', 'not_found')",
            name=op.f("ck_line_flag_result"),
        ),
    )
    op.create_index(op.f("ix_line_flag_starts_at"), "line_flag", ["starts_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_line_flag_starts_at"), table_name="line_flag")
    op.drop_table("line_flag")
