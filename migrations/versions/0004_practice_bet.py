"""practice bet

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17 02:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "practice_bet",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("rated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("price_snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("price_captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fair_snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("fair_captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("fair_multiplicative", sa.Double(), nullable=False),
        sa.Column("fair_power", sa.Double(), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("flagged", sa.Boolean(), nullable=False),
        sa.Column("minimum_value", sa.Double(), nullable=False),
        sa.Column("result", sa.Text(), server_default="pending", nullable=False),
        sa.Column("actual_value", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("graded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("side IN ('over', 'under')", name=op.f("ck_practice_bet_side")),
        sa.CheckConstraint(
            "fair_multiplicative > 0 AND fair_multiplicative < 1",
            name=op.f("ck_practice_bet_fair_multiplicative"),
        ),
        sa.CheckConstraint("fair_power > 0 AND fair_power < 1", name=op.f("ck_practice_bet_fair_power")),
        sa.CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'push', 'void', 'not_found')",
            name=op.f("ck_practice_bet_result"),
        ),
        sa.CheckConstraint(
            "(result = 'pending') = (graded_at IS NULL)", name=op.f("ck_practice_bet_graded_at")
        ),
        sa.CheckConstraint(
            "(result IN ('won', 'lost', 'push')) = (actual_value IS NOT NULL)",
            name=op.f("ck_practice_bet_actual_value"),
        ),
        sa.ForeignKeyConstraint(
            ["price_snapshot_id", "price_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_practice_bet_price_snapshot",
        ),
        sa.ForeignKeyConstraint(
            ["fair_snapshot_id", "fair_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_practice_bet_fair_snapshot",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_practice_bet")),
        sa.UniqueConstraint(
            "price_snapshot_id",
            "price_captured_at",
            "fair_snapshot_id",
            "fair_captured_at",
            "side",
            name="uq_practice_bet_prices_side",
        ),
    )
    op.create_index("ix_practice_bet_fair_snapshot", "practice_bet", ["fair_snapshot_id", "fair_captured_at"])


def downgrade() -> None:
    op.drop_table("practice_bet")
