"""save only changes

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17 09:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "game_read",
        sa.Column("collector_run_id", sa.BigInteger(), nullable=False),
        sa.Column("game_id", sa.BigInteger(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prices", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["collector_run_id"], ["collector_run.id"], name=op.f("fk_game_read_collector_run_id")
        ),
        sa.ForeignKeyConstraint(["game_id"], ["game.id"], name=op.f("fk_game_read_game_id")),
        sa.PrimaryKeyConstraint("collector_run_id", "game_id", name=op.f("pk_game_read")),
    )
    op.create_index(op.f("ix_game_read_game_id"), "game_read", ["game_id"])
    # Until now every reading saved every price, so the readings can be rebuilt from the prices.
    op.execute(
        "INSERT INTO game_read (collector_run_id, game_id, read_at, prices) "
        "SELECT collector_run_id, game_id, max(captured_at), count(*) FROM prop_snapshot GROUP BY 1, 2"
    )

    for table in ("prop_snapshot", "board_line"):
        op.add_column(table, sa.Column("removed", sa.Boolean(), server_default="false", nullable=False))
    op.drop_constraint(op.f("ck_prop_snapshot_has_price"), "prop_snapshot")
    op.create_check_constraint(
        op.f("ck_prop_snapshot_removed"),
        "prop_snapshot",
        "removed = (over_price IS NULL AND under_price IS NULL)",
    )
    op.drop_constraint("uq_prop_snapshot_run_prop", "prop_snapshot")
    op.drop_index("ix_prop_snapshot_prop_captured_at", table_name="prop_snapshot")
    op.create_unique_constraint(
        "uq_prop_snapshot_price",
        "prop_snapshot",
        ["game_id", "player_alias_id", "stat_alias_id", "sportsbook_id", "line", "captured_at"],
    )
    op.create_index(op.f("ix_prop_snapshot_collector_run_id"), "prop_snapshot", ["collector_run_id"])


def downgrade() -> None:
    op.execute("DELETE FROM board_line WHERE removed")
    op.drop_column("board_line", "removed")

    op.execute("DELETE FROM prop_snapshot WHERE removed")
    op.drop_index(op.f("ix_prop_snapshot_collector_run_id"), table_name="prop_snapshot")
    op.drop_constraint("uq_prop_snapshot_price", "prop_snapshot")
    op.create_index(
        "ix_prop_snapshot_prop_captured_at",
        "prop_snapshot",
        ["game_id", "player_alias_id", "stat_alias_id", "sportsbook_id", "captured_at"],
    )
    op.create_unique_constraint(
        "uq_prop_snapshot_run_prop",
        "prop_snapshot",
        [
            "collector_run_id",
            "sportsbook_id",
            "game_id",
            "player_alias_id",
            "stat_alias_id",
            "line",
            "captured_at",
        ],
    )
    op.drop_constraint(op.f("ck_prop_snapshot_removed"), "prop_snapshot")
    op.create_check_constraint(
        op.f("ck_prop_snapshot_has_price"),
        "prop_snapshot",
        "over_price IS NOT NULL OR under_price IS NOT NULL",
    )
    op.drop_column("prop_snapshot", "removed")
    op.drop_table("game_read")
