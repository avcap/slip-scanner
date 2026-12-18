"""practice pick

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-17 13:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROP = ["board_import_id", "player_alias_id", "stat_alias_id", "line"]


def upgrade() -> None:
    op.create_table(
        "practice_pick",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("rated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("board_line_id", sa.BigInteger(), nullable=False),
        sa.Column("fair_snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("fair_captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("fair_multiplicative", sa.Double(), nullable=False),
        sa.Column("fair_power", sa.Double(), nullable=False),
        sa.Column("needs", sa.Double(), nullable=True),
        sa.Column("result", sa.Text(), server_default="pending", nullable=False),
        sa.Column("actual_value", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("graded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("side IN ('over', 'under')", name=op.f("ck_practice_pick_side")),
        sa.CheckConstraint(
            "fair_multiplicative > 0 AND fair_multiplicative < 1",
            name=op.f("ck_practice_pick_fair_multiplicative"),
        ),
        sa.CheckConstraint("fair_power > 0 AND fair_power < 1", name=op.f("ck_practice_pick_fair_power")),
        sa.CheckConstraint("needs > 0", name=op.f("ck_practice_pick_needs")),
        sa.CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'push', 'void', 'not_found')",
            name=op.f("ck_practice_pick_result"),
        ),
        sa.CheckConstraint(
            "(result = 'pending') = (graded_at IS NULL)", name=op.f("ck_practice_pick_graded_at")
        ),
        sa.CheckConstraint(
            "(result IN ('won', 'lost', 'push')) = (actual_value IS NOT NULL)",
            name=op.f("ck_practice_pick_actual_value"),
        ),
        sa.ForeignKeyConstraint(
            ["board_line_id"], ["board_line.id"], name=op.f("fk_practice_pick_board_line_id")
        ),
        sa.ForeignKeyConstraint(
            ["fair_snapshot_id", "fair_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_practice_pick_fair_snapshot",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_practice_pick")),
        sa.UniqueConstraint(
            "board_line_id", "fair_snapshot_id", "fair_captured_at", "side", name="uq_practice_pick_line_side"
        ),
    )
    op.create_index(
        "ix_practice_pick_fair_snapshot", "practice_pick", ["fair_snapshot_id", "fair_captured_at"]
    )

    # A player can have the same line in two games, when an app lists more than one day.
    op.drop_constraint("uq_board_line_import_prop", "board_line")
    op.create_unique_constraint(
        "uq_board_line_import_prop", "board_line", [*PROP, "game_id"], postgresql_nulls_not_distinct=True
    )


def downgrade() -> None:
    op.drop_table("practice_pick")
    op.drop_constraint("uq_board_line_import_prop", "board_line")
    op.create_unique_constraint("uq_board_line_import_prop", "board_line", PROP)
