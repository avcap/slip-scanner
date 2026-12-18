"""placed slips

A placed slip's legs point at the practice log's app picks, which `grade` already grades, instead of at the
canonical player and stat tables, which nothing fills yet. The slip keeps whether it passed the betting rules.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-17 23:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("slip", sa.Column("funds", sa.Text(), nullable=True))
    op.add_column("slip", sa.Column("rules_passed", sa.Boolean(), nullable=True))
    op.add_column("slip", sa.Column("rule_problems", sa.Text(), nullable=True))
    op.create_check_constraint("funds", "slip", "funds IN ('cash', 'bonus')")

    op.add_column("slip_leg", sa.Column("practice_pick_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_slip_leg_practice_pick_id"), "slip_leg", "practice_pick", ["practice_pick_id"], ["id"]
    )
    op.create_index(op.f("ix_slip_leg_practice_pick_id"), "slip_leg", ["practice_pick_id"])
    op.alter_column("slip_leg", "player_id", nullable=True)
    op.alter_column("slip_leg", "stat_type_id", nullable=True)
    op.create_check_constraint(
        "identified",
        "slip_leg",
        "practice_pick_id IS NOT NULL OR (player_id IS NOT NULL AND stat_type_id IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_slip_leg_identified", "slip_leg")
    op.execute("DELETE FROM slip_leg WHERE player_id IS NULL OR stat_type_id IS NULL")
    op.alter_column("slip_leg", "stat_type_id", nullable=False)
    op.alter_column("slip_leg", "player_id", nullable=False)
    op.drop_index(op.f("ix_slip_leg_practice_pick_id"), table_name="slip_leg")
    op.drop_constraint(op.f("fk_slip_leg_practice_pick_id"), "slip_leg")
    op.drop_column("slip_leg", "practice_pick_id")
    op.drop_constraint("ck_slip_funds", "slip")
    op.drop_column("slip", "rule_problems")
    op.drop_column("slip", "rules_passed")
    op.drop_column("slip", "funds")
