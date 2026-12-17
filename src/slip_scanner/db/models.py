"""Database schema."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

Id = Annotated[int, mapped_column(BigInteger, Identity(always=True), primary_key=True)]
Line = Annotated[Decimal, mapped_column(Numeric(6, 2))]
Money = Annotated[Decimal, mapped_column(Numeric(12, 2))]
Multiplier = Annotated[Decimal, mapped_column(Numeric(6, 3))]
Timestamp = Annotated[datetime, mapped_column(DateTime(timezone=True))]


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {str: Text, float: Double, dict[str, Any]: JSONB}


class Source(Base):
    """Anything with its own spelling of players and stats: an odds provider or a pick'em app."""

    __tablename__ = "source"
    __table_args__ = (CheckConstraint("kind IN ('odds_provider', 'pickem_app')", name="kind"),)

    id: Mapped[Id]
    key: Mapped[str] = mapped_column(unique=True)
    kind: Mapped[str]


class Sportsbook(Base):
    __tablename__ = "sportsbook"

    id: Mapped[Id]
    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]


class Game(Base):
    __tablename__ = "game"
    __table_args__ = (UniqueConstraint("source_id", "external_id"),)

    id: Mapped[Id]
    source_id: Mapped[int] = mapped_column(ForeignKey("source.id"))
    external_id: Mapped[str]
    home_team: Mapped[str]
    away_team: Mapped[str]
    starts_at: Mapped[Timestamp] = mapped_column(index=True)


class Player(Base):
    __tablename__ = "player"

    id: Mapped[Id]
    full_name: Mapped[str] = mapped_column(index=True)


class StatType(Base):
    __tablename__ = "stat_type"

    id: Mapped[Id]
    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]


class PlayerAlias(Base):
    """A source's spelling of a player. player_id stays null until the name is matched."""

    __tablename__ = "player_alias"
    __table_args__ = (UniqueConstraint("source_id", "raw_name"),)

    id: Mapped[Id]
    source_id: Mapped[int] = mapped_column(ForeignKey("source.id"))
    raw_name: Mapped[str]
    player_id: Mapped[int | None] = mapped_column(ForeignKey("player.id"), index=True)


class StatAlias(Base):
    """A source's name for a stat. stat_type_id stays null until the name is matched."""

    __tablename__ = "stat_alias"
    __table_args__ = (UniqueConstraint("source_id", "raw_name"),)

    id: Mapped[Id]
    source_id: Mapped[int] = mapped_column(ForeignKey("source.id"))
    raw_name: Mapped[str]
    stat_type_id: Mapped[int | None] = mapped_column(ForeignKey("stat_type.id"), index=True)


class CollectorRun(Base):
    """One pull of one or more games. Ticks with nothing due leave no row."""

    __tablename__ = "collector_run"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="status"),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="finished"),
    )

    id: Mapped[Id]
    source_id: Mapped[int] = mapped_column(ForeignKey("source.id"), index=True)
    # The name of the pull in collector.yaml, such as "closing".
    pull: Mapped[str]
    started_at: Mapped[Timestamp] = mapped_column(server_default=func.now())
    finished_at: Mapped[Timestamp | None]
    status: Mapped[str] = mapped_column(server_default="running")
    requests_made: Mapped[int] = mapped_column(Integer, server_default="0")
    credits_used: Mapped[int] = mapped_column(Integer, server_default="0")
    quota_remaining: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None]


class PropSnapshot(Base):
    """One sportsbook's price for one prop at one moment. Append-only.

    Partitioned by month of captured_at, so every key has to include that column. The partitions are created
    by slip_scanner.db.partitions, not by migrations.
    """

    __tablename__ = "prop_snapshot"
    __table_args__ = (
        PrimaryKeyConstraint("id", "captured_at"),
        UniqueConstraint(
            "collector_run_id",
            "sportsbook_id",
            "game_id",
            "player_alias_id",
            "stat_alias_id",
            "line",
            "captured_at",
            name="uq_prop_snapshot_run_prop",
        ),
        CheckConstraint("over_price IS NOT NULL OR under_price IS NOT NULL", name="has_price"),
        CheckConstraint("over_price <= -100 OR over_price >= 100", name="over_price"),
        CheckConstraint("under_price <= -100 OR under_price >= 100", name="under_price"),
        # Latest and closing price lookups for one prop.
        Index(
            "ix_prop_snapshot_prop_captured_at",
            "game_id",
            "player_alias_id",
            "stat_alias_id",
            "sportsbook_id",
            "captured_at",
        ),
        {"postgresql_partition_by": "RANGE (captured_at)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    collector_run_id: Mapped[int] = mapped_column(ForeignKey("collector_run.id"))
    sportsbook_id: Mapped[int] = mapped_column(ForeignKey("sportsbook.id"))
    game_id: Mapped[int] = mapped_column(ForeignKey("game.id"))
    player_alias_id: Mapped[int] = mapped_column(ForeignKey("player_alias.id"))
    stat_alias_id: Mapped[int] = mapped_column(ForeignKey("stat_alias.id"))
    line: Mapped[Line]
    over_price: Mapped[int | None] = mapped_column(Integer)
    under_price: Mapped[int | None] = mapped_column(Integer)
    captured_at: Mapped[Timestamp]
    provider_updated_at: Mapped[Timestamp | None]


class BoardImport(Base):
    __tablename__ = "board_import"
    __table_args__ = (Index(None, "source_id", "imported_at"),)

    id: Mapped[Id]
    source_id: Mapped[int] = mapped_column(ForeignKey("source.id"))
    adapter: Mapped[str]
    file_name: Mapped[str | None]
    file_sha256: Mapped[str | None]
    imported_at: Mapped[Timestamp] = mapped_column(server_default=func.now())


class BoardLine(Base):
    __tablename__ = "board_line"
    __table_args__ = (
        # Named by hand: the generated name is over Postgres's 63-character limit.
        UniqueConstraint(
            "board_import_id", "player_alias_id", "stat_alias_id", "line", name="uq_board_line_import_prop"
        ),
        CheckConstraint("over_multiplier > 0", name="over_multiplier"),
        CheckConstraint("under_multiplier > 0", name="under_multiplier"),
    )

    id: Mapped[Id]
    board_import_id: Mapped[int] = mapped_column(ForeignKey("board_import.id", ondelete="CASCADE"))
    player_alias_id: Mapped[int] = mapped_column(ForeignKey("player_alias.id"), index=True)
    stat_alias_id: Mapped[int] = mapped_column(ForeignKey("stat_alias.id"))
    game_id: Mapped[int | None] = mapped_column(ForeignKey("game.id"), index=True)
    line: Mapped[Line]
    # The app's payout multiplier for each side. Null when the side is not offered, or when the app or file
    # never gives one, like PrizePicks.
    over_multiplier: Mapped[Multiplier | None]
    under_multiplier: Mapped[Multiplier | None]


class Slip(Base):
    """A slip that was actually played."""

    __tablename__ = "slip"
    __table_args__ = (
        CheckConstraint("payout_type IN ('all_or_nothing', 'flex')", name="payout_type"),
        CheckConstraint("status IN ('open', 'settled', 'void')", name="status"),
        CheckConstraint("(status = 'open') = (settled_at IS NULL)", name="settled_at"),
        CheckConstraint("(status = 'open') = (payout_amount IS NULL)", name="settled_payout"),
        CheckConstraint("stake > 0", name="stake"),
        CheckConstraint("payout_amount >= 0", name="payout_amount"),
        CheckConstraint("bankroll > 0", name="bankroll"),
    )

    id: Mapped[Id]
    source_id: Mapped[int] = mapped_column(ForeignKey("source.id"), index=True)
    placed_at: Mapped[Timestamp] = mapped_column(index=True)
    payout_type: Mapped[str]
    # Multiplier by legs hit, as played and with any boost included: {"3": 6.0}
    payout_schedule: Mapped[dict[str, Any]]
    payout_table_version: Mapped[str | None]
    boost: Mapped[str | None]
    stake: Mapped[Money]
    bankroll: Mapped[Money | None]
    # Net EV per 1 staked when played. Null when none was computed.
    expected_value: Mapped[float | None]
    status: Mapped[str] = mapped_column(server_default="open")
    settled_at: Mapped[Timestamp | None]
    # Total returned, stake included.
    payout_amount: Mapped[Money | None]

    legs: Mapped[list["SlipLeg"]] = relationship(
        back_populates="slip", cascade="all, delete-orphan", order_by="SlipLeg.leg_no"
    )


class SlipLeg(Base):
    __tablename__ = "slip_leg"
    __table_args__ = (
        UniqueConstraint("slip_id", "leg_no"),
        CheckConstraint("leg_no >= 1", name="leg_no"),
        CheckConstraint("side IN ('over', 'under')", name="side"),
        CheckConstraint("result IN ('pending', 'hit', 'miss', 'push', 'void')", name="result"),
        CheckConstraint("fair_probability > 0 AND fair_probability < 1", name="fair_probability"),
        CheckConstraint("closing_probability > 0 AND closing_probability < 1", name="closing_probability"),
    )

    id: Mapped[Id]
    slip_id: Mapped[int] = mapped_column(ForeignKey("slip.id", ondelete="CASCADE"))
    leg_no: Mapped[int] = mapped_column(SmallInteger)
    board_line_id: Mapped[int | None] = mapped_column(ForeignKey("board_line.id"), index=True)
    game_id: Mapped[int | None] = mapped_column(ForeignKey("game.id"), index=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("player.id"), index=True)
    stat_type_id: Mapped[int] = mapped_column(ForeignKey("stat_type.id"))
    side: Mapped[str]
    line: Mapped[Line]
    # Probability of the side played, at the time it was played and at close.
    fair_probability: Mapped[float]
    devig_method: Mapped[str]
    closing_probability: Mapped[float | None]
    result: Mapped[str] = mapped_column(server_default="pending")
    actual_value: Mapped[Line | None]

    slip: Mapped[Slip] = relationship(back_populates="legs")


class SlipLegQuote(Base):
    """A snapshot that a leg's entry or closing probability was computed from."""

    __tablename__ = "slip_leg_quote"
    __table_args__ = (
        CheckConstraint("role IN ('entry', 'closing')", name="role"),
        ForeignKeyConstraint(
            ["prop_snapshot_id", "snapshot_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_slip_leg_quote_prop_snapshot",
        ),
        Index("ix_slip_leg_quote_prop_snapshot", "prop_snapshot_id", "snapshot_captured_at"),
    )

    slip_leg_id: Mapped[int] = mapped_column(ForeignKey("slip_leg.id", ondelete="CASCADE"), primary_key=True)
    prop_snapshot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    role: Mapped[str] = mapped_column(primary_key=True)
    snapshot_captured_at: Mapped[Timestamp]
