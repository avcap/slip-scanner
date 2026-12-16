"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-16 13:02:51.333867
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "player",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player")),
    )
    op.create_index(op.f("ix_player_full_name"), "player", ["full_name"], unique=False)
    op.create_table(
        "source",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.CheckConstraint("kind IN ('odds_provider', 'pickem_app')", name=op.f("ck_source_kind")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_source")),
        sa.UniqueConstraint("key", name=op.f("uq_source_key")),
    )
    op.create_table(
        "sportsbook",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sportsbook")),
        sa.UniqueConstraint("key", name=op.f("uq_sportsbook_key")),
    )
    op.create_table(
        "stat_type",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stat_type")),
        sa.UniqueConstraint("key", name=op.f("uq_stat_type_key")),
    )
    op.create_table(
        "board_import",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("adapter", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=True),
        sa.Column("file_sha256", sa.Text(), nullable=True),
        sa.Column("imported_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], name=op.f("fk_board_import_source_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_board_import")),
    )
    op.create_index(
        op.f("ix_board_import_source_id_imported_at"),
        "board_import",
        ["source_id", "imported_at"],
        unique=False,
    )
    op.create_table(
        "collector_run",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), server_default="running", nullable=False),
        sa.Column("requests_made", sa.Integer(), server_default="0", nullable=False),
        sa.Column("quota_remaining", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(status = 'running') = (finished_at IS NULL)", name=op.f("ck_collector_run_finished")
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')", name=op.f("ck_collector_run_status")
        ),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], name=op.f("fk_collector_run_source_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_collector_run")),
    )
    op.create_index(op.f("ix_collector_run_source_id"), "collector_run", ["source_id"], unique=False)
    op.create_table(
        "game",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("home_team", sa.Text(), nullable=False),
        sa.Column("away_team", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], name=op.f("fk_game_source_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_game")),
        sa.UniqueConstraint("source_id", "external_id", name=op.f("uq_game_source_id_external_id")),
    )
    op.create_index(op.f("ix_game_starts_at"), "game", ["starts_at"], unique=False)
    op.create_table(
        "player_alias",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("raw_name", sa.Text(), nullable=False),
        sa.Column("player_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["player_id"], ["player.id"], name=op.f("fk_player_alias_player_id")),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], name=op.f("fk_player_alias_source_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_player_alias")),
        sa.UniqueConstraint("source_id", "raw_name", name=op.f("uq_player_alias_source_id_raw_name")),
    )
    op.create_index(op.f("ix_player_alias_player_id"), "player_alias", ["player_id"], unique=False)
    op.create_table(
        "slip",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payout_type", sa.Text(), nullable=False),
        sa.Column("payout_schedule", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payout_table_version", sa.Text(), nullable=True),
        sa.Column("boost", sa.Text(), nullable=True),
        sa.Column("stake", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("bankroll", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("expected_value", sa.Double(), nullable=True),
        sa.Column("status", sa.Text(), server_default="open", nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payout_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.CheckConstraint(
            "(status = 'open') = (payout_amount IS NULL)", name=op.f("ck_slip_settled_payout")
        ),
        sa.CheckConstraint("(status = 'open') = (settled_at IS NULL)", name=op.f("ck_slip_settled_at")),
        sa.CheckConstraint("payout_type IN ('all_or_nothing', 'flex')", name=op.f("ck_slip_payout_type")),
        sa.CheckConstraint("status IN ('open', 'settled', 'void')", name=op.f("ck_slip_status")),
        sa.CheckConstraint("bankroll > 0", name=op.f("ck_slip_bankroll")),
        sa.CheckConstraint("payout_amount >= 0", name=op.f("ck_slip_payout_amount")),
        sa.CheckConstraint("stake > 0", name=op.f("ck_slip_stake")),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], name=op.f("fk_slip_source_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_slip")),
    )
    op.create_index(op.f("ix_slip_placed_at"), "slip", ["placed_at"], unique=False)
    op.create_index(op.f("ix_slip_source_id"), "slip", ["source_id"], unique=False)
    op.create_table(
        "stat_alias",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("raw_name", sa.Text(), nullable=False),
        sa.Column("stat_type_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], name=op.f("fk_stat_alias_source_id")),
        sa.ForeignKeyConstraint(["stat_type_id"], ["stat_type.id"], name=op.f("fk_stat_alias_stat_type_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stat_alias")),
        sa.UniqueConstraint("source_id", "raw_name", name=op.f("uq_stat_alias_source_id_raw_name")),
    )
    op.create_index(op.f("ix_stat_alias_stat_type_id"), "stat_alias", ["stat_type_id"], unique=False)
    op.create_table(
        "board_line",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("board_import_id", sa.BigInteger(), nullable=False),
        sa.Column("player_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("stat_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("game_id", sa.BigInteger(), nullable=True),
        sa.Column("line", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.ForeignKeyConstraint(
            ["board_import_id"],
            ["board_import.id"],
            name=op.f("fk_board_line_board_import_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["game_id"], ["game.id"], name=op.f("fk_board_line_game_id")),
        sa.ForeignKeyConstraint(
            ["player_alias_id"], ["player_alias.id"], name=op.f("fk_board_line_player_alias_id")
        ),
        sa.ForeignKeyConstraint(
            ["stat_alias_id"], ["stat_alias.id"], name=op.f("fk_board_line_stat_alias_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_board_line")),
        sa.UniqueConstraint(
            "board_import_id", "player_alias_id", "stat_alias_id", "line", name="uq_board_line_import_prop"
        ),
    )
    op.create_index(op.f("ix_board_line_game_id"), "board_line", ["game_id"], unique=False)
    op.create_index(op.f("ix_board_line_player_alias_id"), "board_line", ["player_alias_id"], unique=False)
    op.create_table(
        "prop_snapshot",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("collector_run_id", sa.BigInteger(), nullable=False),
        sa.Column("sportsbook_id", sa.BigInteger(), nullable=False),
        sa.Column("game_id", sa.BigInteger(), nullable=False),
        sa.Column("player_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("stat_alias_id", sa.BigInteger(), nullable=False),
        sa.Column("line", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("over_price", sa.Integer(), nullable=True),
        sa.Column("under_price", sa.Integer(), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "over_price <= -100 OR over_price >= 100", name=op.f("ck_prop_snapshot_over_price")
        ),
        sa.CheckConstraint(
            "over_price IS NOT NULL OR under_price IS NOT NULL", name=op.f("ck_prop_snapshot_has_price")
        ),
        sa.CheckConstraint(
            "under_price <= -100 OR under_price >= 100", name=op.f("ck_prop_snapshot_under_price")
        ),
        sa.ForeignKeyConstraint(
            ["collector_run_id"], ["collector_run.id"], name=op.f("fk_prop_snapshot_collector_run_id")
        ),
        sa.ForeignKeyConstraint(["game_id"], ["game.id"], name=op.f("fk_prop_snapshot_game_id")),
        sa.ForeignKeyConstraint(
            ["player_alias_id"], ["player_alias.id"], name=op.f("fk_prop_snapshot_player_alias_id")
        ),
        sa.ForeignKeyConstraint(
            ["sportsbook_id"], ["sportsbook.id"], name=op.f("fk_prop_snapshot_sportsbook_id")
        ),
        sa.ForeignKeyConstraint(
            ["stat_alias_id"], ["stat_alias.id"], name=op.f("fk_prop_snapshot_stat_alias_id")
        ),
        sa.PrimaryKeyConstraint("id", "captured_at", name=op.f("pk_prop_snapshot")),
        sa.UniqueConstraint(
            "collector_run_id",
            "sportsbook_id",
            "game_id",
            "player_alias_id",
            "stat_alias_id",
            "line",
            "captured_at",
            name="uq_prop_snapshot_run_prop",
        ),
        postgresql_partition_by="RANGE (captured_at)",
    )
    op.create_index(
        "ix_prop_snapshot_prop_captured_at",
        "prop_snapshot",
        ["game_id", "player_alias_id", "stat_alias_id", "sportsbook_id", "captured_at"],
        unique=False,
    )
    op.create_table(
        "slip_leg",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slip_id", sa.BigInteger(), nullable=False),
        sa.Column("leg_no", sa.SmallInteger(), nullable=False),
        sa.Column("board_line_id", sa.BigInteger(), nullable=True),
        sa.Column("game_id", sa.BigInteger(), nullable=True),
        sa.Column("player_id", sa.BigInteger(), nullable=False),
        sa.Column("stat_type_id", sa.BigInteger(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("line", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("fair_probability", sa.Double(), nullable=False),
        sa.Column("devig_method", sa.Text(), nullable=False),
        sa.Column("closing_probability", sa.Double(), nullable=True),
        sa.Column("result", sa.Text(), server_default="pending", nullable=False),
        sa.Column("actual_value", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.CheckConstraint(
            "result IN ('pending', 'hit', 'miss', 'push', 'void')", name=op.f("ck_slip_leg_result")
        ),
        sa.CheckConstraint("side IN ('over', 'under')", name=op.f("ck_slip_leg_side")),
        sa.CheckConstraint(
            "closing_probability > 0 AND closing_probability < 1",
            name=op.f("ck_slip_leg_closing_probability"),
        ),
        sa.CheckConstraint(
            "fair_probability > 0 AND fair_probability < 1", name=op.f("ck_slip_leg_fair_probability")
        ),
        sa.CheckConstraint("leg_no >= 1", name=op.f("ck_slip_leg_leg_no")),
        sa.ForeignKeyConstraint(["board_line_id"], ["board_line.id"], name=op.f("fk_slip_leg_board_line_id")),
        sa.ForeignKeyConstraint(["game_id"], ["game.id"], name=op.f("fk_slip_leg_game_id")),
        sa.ForeignKeyConstraint(["player_id"], ["player.id"], name=op.f("fk_slip_leg_player_id")),
        sa.ForeignKeyConstraint(
            ["slip_id"], ["slip.id"], name=op.f("fk_slip_leg_slip_id"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["stat_type_id"], ["stat_type.id"], name=op.f("fk_slip_leg_stat_type_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_slip_leg")),
        sa.UniqueConstraint("slip_id", "leg_no", name=op.f("uq_slip_leg_slip_id_leg_no")),
    )
    op.create_index(op.f("ix_slip_leg_board_line_id"), "slip_leg", ["board_line_id"], unique=False)
    op.create_index(op.f("ix_slip_leg_game_id"), "slip_leg", ["game_id"], unique=False)
    op.create_index(op.f("ix_slip_leg_player_id"), "slip_leg", ["player_id"], unique=False)
    op.create_table(
        "slip_leg_quote",
        sa.Column("slip_leg_id", sa.BigInteger(), nullable=False),
        sa.Column("prop_snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("snapshot_captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('entry', 'closing')", name=op.f("ck_slip_leg_quote_role")),
        sa.ForeignKeyConstraint(
            ["prop_snapshot_id", "snapshot_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_slip_leg_quote_prop_snapshot",
        ),
        sa.ForeignKeyConstraint(
            ["slip_leg_id"], ["slip_leg.id"], name=op.f("fk_slip_leg_quote_slip_leg_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("slip_leg_id", "prop_snapshot_id", "role", name=op.f("pk_slip_leg_quote")),
    )
    op.create_index(
        "ix_slip_leg_quote_prop_snapshot",
        "slip_leg_quote",
        ["prop_snapshot_id", "snapshot_captured_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_slip_leg_quote_prop_snapshot", table_name="slip_leg_quote")
    op.drop_table("slip_leg_quote")
    op.drop_index(op.f("ix_slip_leg_player_id"), table_name="slip_leg")
    op.drop_index(op.f("ix_slip_leg_game_id"), table_name="slip_leg")
    op.drop_index(op.f("ix_slip_leg_board_line_id"), table_name="slip_leg")
    op.drop_table("slip_leg")
    op.drop_index("ix_prop_snapshot_prop_captured_at", table_name="prop_snapshot")
    op.drop_table("prop_snapshot")
    op.drop_index(op.f("ix_board_line_player_alias_id"), table_name="board_line")
    op.drop_index(op.f("ix_board_line_game_id"), table_name="board_line")
    op.drop_table("board_line")
    op.drop_index(op.f("ix_stat_alias_stat_type_id"), table_name="stat_alias")
    op.drop_table("stat_alias")
    op.drop_index(op.f("ix_slip_source_id"), table_name="slip")
    op.drop_index(op.f("ix_slip_placed_at"), table_name="slip")
    op.drop_table("slip")
    op.drop_index(op.f("ix_player_alias_player_id"), table_name="player_alias")
    op.drop_table("player_alias")
    op.drop_index(op.f("ix_game_starts_at"), table_name="game")
    op.drop_table("game")
    op.drop_index(op.f("ix_collector_run_source_id"), table_name="collector_run")
    op.drop_table("collector_run")
    op.drop_index(op.f("ix_board_import_source_id_imported_at"), table_name="board_import")
    op.drop_table("board_import")
    op.drop_table("stat_type")
    op.drop_table("sportsbook")
    op.drop_table("source")
    op.drop_index(op.f("ix_player_full_name"), table_name="player")
    op.drop_table("player")
