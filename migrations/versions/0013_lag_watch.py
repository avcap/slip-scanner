"""the lag watch saves every read and every lag play

`lag_read` holds each prop at each look: the app's number and payouts beside each book's main number.
`lag_play` holds each lag play the watch found, and its result after the game. Founder, 2026-12-20.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-21 01:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "lag_read",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sport", sa.Text(), nullable=False),
        sa.Column("home_team", sa.Text(), nullable=False),
        sa.Column("away_team", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("player_key", sa.Text(), nullable=False),
        sa.Column("stat", sa.Text(), nullable=False),
        sa.Column("app", sa.Text(), nullable=False),
        sa.Column("app_line", sa.Numeric(6, 2), nullable=True),
        sa.Column("app_over_pays", sa.Numeric(6, 3), nullable=True),
        sa.Column("app_under_pays", sa.Numeric(6, 3), nullable=True),
        sa.Column("book_lines", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lag_read")),
        sa.UniqueConstraint(
            "read_at", "sport", "home_team", "player_key", "stat", name="uq_lag_read_look_prop"
        ),
    )
    op.create_index("ix_lag_read_read_at", "lag_read", ["read_at"])
    op.create_table(
        "lag_play",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sport", sa.Text(), nullable=False),
        sa.Column("home_team", sa.Text(), nullable=False),
        sa.Column("away_team", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("player", sa.Text(), nullable=False),
        sa.Column("player_key", sa.Text(), nullable=False),
        sa.Column("stat", sa.Text(), nullable=False),
        sa.Column("app", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("app_line", sa.Numeric(6, 2), nullable=False),
        sa.Column("app_over_pays", sa.Numeric(6, 3), nullable=True),
        sa.Column("app_under_pays", sa.Numeric(6, 3), nullable=True),
        sa.Column("moved", postgresql.JSONB(), nullable=False),
        sa.Column("others", postgresql.JSONB(), nullable=False),
        sa.Column("same", postgresql.JSONB(), nullable=True),
        sa.Column("origin", sa.Text(), server_default="watch", nullable=False),
        sa.Column("actual_value", sa.Integer(), nullable=True),
        sa.Column("result", sa.Text(), server_default="pending", nullable=False),
        sa.Column("graded_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lag_play")),
        sa.UniqueConstraint(
            "found_at", "sport", "home_team", "player_key", "stat", "side", name="uq_lag_play_look_pick"
        ),
        sa.CheckConstraint("side IN ('over', 'under')", name=op.f("ck_lag_play_side")),
        sa.CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'did_not_play', 'not_found')",
            name=op.f("ck_lag_play_result"),
        ),
    )
    op.create_index("ix_lag_play_found_at", "lag_play", ["found_at"])
    op.create_index("ix_lag_play_starts_at", "lag_play", ["starts_at"])


def downgrade() -> None:
    op.drop_table("lag_play")
    op.drop_table("lag_read")
