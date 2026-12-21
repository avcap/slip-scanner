"""Database schema."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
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


class GameRead(Base):
    """One reading of one game's props, so the last time they were checked is known even when none changed."""

    __tablename__ = "game_read"

    collector_run_id: Mapped[int] = mapped_column(ForeignKey("collector_run.id"), primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("game.id"), primary_key=True, index=True)
    read_at: Mapped[Timestamp]
    # How many prices there were. 0 when the source had not posted any, or had taken them down.
    prices: Mapped[int] = mapped_column(Integer)


class PropSnapshot(Base):
    """One sportsbook's price for one prop, from the moment it was first seen. Append-only.

    A row is added only when a line is new, its price changes, or the book takes it down. So the price at any
    moment is the latest row at that moment, as long as `game_read` shows the game was still being read.

    Partitioned by month of captured_at, so every key has to include that column. The partitions are created
    by slip_scanner.db.partitions, not by migrations.
    """

    __tablename__ = "prop_snapshot"
    __table_args__ = (
        PrimaryKeyConstraint("id", "captured_at"),
        UniqueConstraint(
            "game_id",
            "player_alias_id",
            "stat_alias_id",
            "sportsbook_id",
            "line",
            "captured_at",
            name="uq_prop_snapshot_price",
        ),
        CheckConstraint("removed = (over_price IS NULL AND under_price IS NULL)", name="removed"),
        CheckConstraint("over_price <= -100 OR over_price >= 100", name="over_price"),
        CheckConstraint("under_price <= -100 OR under_price >= 100", name="under_price"),
        {"postgresql_partition_by": "RANGE (captured_at)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    collector_run_id: Mapped[int] = mapped_column(ForeignKey("collector_run.id"), index=True)
    sportsbook_id: Mapped[int] = mapped_column(ForeignKey("sportsbook.id"))
    game_id: Mapped[int] = mapped_column(ForeignKey("game.id"))
    player_alias_id: Mapped[int] = mapped_column(ForeignKey("player_alias.id"))
    stat_alias_id: Mapped[int] = mapped_column(ForeignKey("stat_alias.id"))
    line: Mapped[Line]
    over_price: Mapped[int | None] = mapped_column(Integer)
    under_price: Mapped[int | None] = mapped_column(Integer)
    # The book no longer offers this line.
    removed: Mapped[bool] = mapped_column(Boolean, server_default="false")
    captured_at: Mapped[Timestamp]
    provider_updated_at: Mapped[Timestamp | None]


class PracticeBet(Base):
    """A bet the line comparison rated. Nothing was staked: it is graded to see whether the ratings hold up.

    A bet is rated on every run, and gets a new row when either of the two prices has changed.
    """

    __tablename__ = "practice_bet"
    __table_args__ = (
        UniqueConstraint(
            "price_snapshot_id",
            "price_captured_at",
            "fair_snapshot_id",
            "fair_captured_at",
            "side",
            name="uq_practice_bet_prices_side",
        ),
        Index("ix_practice_bet_fair_snapshot", "fair_snapshot_id", "fair_captured_at"),
        ForeignKeyConstraint(
            ["price_snapshot_id", "price_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_practice_bet_price_snapshot",
        ),
        ForeignKeyConstraint(
            ["fair_snapshot_id", "fair_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_practice_bet_fair_snapshot",
        ),
        CheckConstraint("side IN ('over', 'under')", name="side"),
        CheckConstraint("fair_multiplicative > 0 AND fair_multiplicative < 1", name="fair_multiplicative"),
        CheckConstraint("fair_power > 0 AND fair_power < 1", name="fair_power"),
        CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'push', 'void', 'not_found')",
            name="result",
        ),
        CheckConstraint("(result = 'pending') = (graded_at IS NULL)", name="graded_at"),
        CheckConstraint(
            "(result IN ('won', 'lost', 'push')) = (actual_value IS NOT NULL)", name="actual_value"
        ),
    )

    id: Mapped[Id]
    rated_at: Mapped[Timestamp] = mapped_column(server_default=func.now())
    # The price the bet would have been placed at, and the sharp price it was judged by.
    price_snapshot_id: Mapped[int] = mapped_column(BigInteger)
    price_captured_at: Mapped[Timestamp]
    fair_snapshot_id: Mapped[int] = mapped_column(BigInteger)
    fair_captured_at: Mapped[Timestamp]
    side: Mapped[str]
    # Fair probability of this side by each devig method.
    fair_multiplicative: Mapped[float]
    fair_power: Mapped[float]
    # Net EV per 1 staked, at the lower of the two probabilities.
    value: Mapped[float]
    # Whether it reached the cut-off on both looks, and the cut-off at the time.
    flagged: Mapped[bool]
    minimum_value: Mapped[float]
    # not_found: the player is in neither the box score nor the rosters, so the bet cannot be graded.
    result: Mapped[str] = mapped_column(server_default="pending")
    actual_value: Mapped[Line | None]
    graded_at: Mapped[Timestamp | None]


class PracticePick(Base):
    """A pick'em app pick the line comparison listed. Like PracticeBet, for apps, which pay per entry."""

    __tablename__ = "practice_pick"
    __table_args__ = (
        UniqueConstraint(
            "board_line_id",
            "fair_snapshot_id",
            "fair_captured_at",
            "side",
            "series",
            name="uq_practice_pick_line_side",
        ),
        Index("ix_practice_pick_fair_snapshot", "fair_snapshot_id", "fair_captured_at"),
        ForeignKeyConstraint(
            ["fair_snapshot_id", "fair_captured_at"],
            ["prop_snapshot.id", "prop_snapshot.captured_at"],
            name="fk_practice_pick_fair_snapshot",
        ),
        CheckConstraint("side IN ('over', 'under')", name="side"),
        CheckConstraint("fair_multiplicative > 0 AND fair_multiplicative < 1", name="fair_multiplicative"),
        CheckConstraint("fair_power > 0 AND fair_power < 1", name="fair_power"),
        CheckConstraint("needs > 0", name="needs"),
        CheckConstraint("series IN ('normal', 'synced')", name="series"),
        CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'push', 'void', 'not_found')",
            name="result",
        ),
        CheckConstraint("(result = 'pending') = (graded_at IS NULL)", name="graded_at"),
        CheckConstraint(
            "(result IN ('won', 'lost', 'push')) = (actual_value IS NOT NULL)", name="actual_value"
        ),
    )

    id: Mapped[Id]
    rated_at: Mapped[Timestamp] = mapped_column(server_default=func.now())
    # "synced" when the fair book was read the moment another book put out a new price, so the two prices
    # are from the same moment. Such ratings are kept apart from the book's ordinary ones.
    series: Mapped[str] = mapped_column(server_default="normal")
    board_line_id: Mapped[int] = mapped_column(ForeignKey("board_line.id"))
    fair_snapshot_id: Mapped[int] = mapped_column(BigInteger)
    fair_captured_at: Mapped[Timestamp]
    # When the fair book made that price, as of this rating: its own stamp, or when it was read for a book
    # that sends none. `rated_at` minus this is how old the price was. Null for rows from before 0008.
    fair_priced_at: Mapped[Timestamp | None]
    side: Mapped[str]
    fair_multiplicative: Mapped[float]
    fair_power: Mapped[float]
    # The chance at which the pick broke even, by config/payouts.yaml at the time. Null without payouts.
    needs: Mapped[float | None]
    result: Mapped[str] = mapped_column(server_default="pending")
    actual_value: Mapped[Line | None]
    graded_at: Mapped[Timestamp | None]


class LineFlag(Base):
    """A leg a fair book rated at the minimum value or more before its game, and what the app did afterwards.

    One row for each game, player, stat and side, from the first such rating. It names them in words and
    links to no other row: the lines and ratings it was made from are moved to the archive after a while.
    """

    __tablename__ = "line_flag"
    __table_args__ = (
        UniqueConstraint("game_id", "player_alias_id", "stat_alias_id", "side", name="uq_line_flag_leg"),
        CheckConstraint("side IN ('over', 'under')", name="side"),
        CheckConstraint("mark IN ('green', 'red', 'flat')", name="mark"),
        CheckConstraint("result IN ('pending', 'won', 'lost', 'push', 'void', 'not_found')", name="result"),
    )

    id: Mapped[Id]
    app: Mapped[str]
    game_id: Mapped[int] = mapped_column(BigInteger)
    player_alias_id: Mapped[int] = mapped_column(BigInteger)
    stat_alias_id: Mapped[int] = mapped_column(BigInteger)
    side: Mapped[str]
    game: Mapped[str]
    starts_at: Mapped[Timestamp] = mapped_column(index=True)
    player: Mapped[str]
    stat: Mapped[str]
    # The app's line and that side's payout multiplier when the leg was flagged.
    line: Mapped[Line]
    multiplier: Mapped[Multiplier | None]
    flagged_at: Mapped[Timestamp]
    # Each fair book's value for the leg at that moment, like 0.05 for 5%. Null when the book had no price.
    pinnacle_edge: Mapped[float | None]
    fanduel_edge: Mapped[float | None]
    # green: the app later moved toward the flagged side. red: away from it. flat: it did not move.
    mark: Mapped[str]
    moved_at: Mapped[Timestamp | None]
    moved_line: Mapped[Line | None]
    moved_multiplier: Mapped[Multiplier | None]
    result: Mapped[str] = mapped_column(server_default="pending")


class LineGap(Base):
    """A book's number for a prop beside the app's, at one scan before the game. A strategy of its own.

    One row for each prop, book and scan. When the numbers differ, `side` is the side of the app's number that
    the book's number favours. Like LineFlag, it names everything in words and links to no other row.
    """

    __tablename__ = "line_gap"
    __table_args__ = (
        UniqueConstraint(
            "game_id", "player_alias_id", "stat_alias_id", "book", "scan", name="uq_line_gap_prop_book_scan"
        ),
        CheckConstraint("side IN ('over', 'under')", name="side"),
        CheckConstraint(
            "result IN ('pending', 'won', 'lost', 'push', 'same', 'void', 'not_found')", name="result"
        ),
    )

    id: Mapped[Id]
    app: Mapped[str]
    book: Mapped[str]
    # Which look this is: the name of the collector's pull that read both numbers, like early or late, or
    # `last` for the numbers as they last stood before the game, whoever read them.
    scan: Mapped[str] = mapped_column(server_default="last")
    # The app's own game, player and stat.
    game_id: Mapped[int] = mapped_column(BigInteger)
    player_alias_id: Mapped[int] = mapped_column(BigInteger)
    stat_alias_id: Mapped[int] = mapped_column(BigInteger)
    home_team: Mapped[str]
    away_team: Mapped[str]
    starts_at: Mapped[Timestamp] = mapped_column(index=True)
    player: Mapped[str]
    # The market, like player_points.
    stat: Mapped[str]
    app_line: Mapped[Line]
    # The book's main number: of the numbers it offers, the one priced closest to even.
    book_line: Mapped[Line]
    # In points: the book's number minus the app's. 0 when they are the same.
    difference: Mapped[Line]
    over_price: Mapped[int]
    under_price: Mapped[int]
    # When that number and price of the book's were first saved.
    book_seen_at: Mapped[Timestamp]
    # Under when the app's number is higher than the book's, over when it is lower, null when the same.
    side: Mapped[str | None]
    actual_value: Mapped[int | None]
    # won, lost or push: how `side` came out at the app's number. same: graded, and the numbers were the same.
    result: Mapped[str] = mapped_column(server_default="pending")


class LagRead(Base):
    """One prop at one look of the lag watch: the app's number and payouts beside each book's main number.

    The record of everything the watch read, so a lag play can be checked against the numbers it came from.
    Like LineGap, it names everything in words and links to no other row.
    """

    __tablename__ = "lag_read"
    __table_args__ = (
        UniqueConstraint("read_at", "sport", "home_team", "player_key", "stat", name="uq_lag_read_look_prop"),
    )

    id: Mapped[Id]
    read_at: Mapped[Timestamp] = mapped_column(index=True)
    sport: Mapped[str]
    home_team: Mapped[str]
    away_team: Mapped[str]
    starts_at: Mapped[Timestamp]
    # The player's name with only its letters, which is how the watch matches a book's player to the app's.
    player_key: Mapped[str]
    # The market, like player_points.
    stat: Mapped[str]
    app: Mapped[str]
    # Null when the app had no single number up for the prop at this look.
    app_line: Mapped[Line | None]
    app_over_pays: Mapped[Multiplier | None]
    app_under_pays: Mapped[Multiplier | None]
    # Each book's main number: {"bovada": "24.5", ...}.
    book_lines: Mapped[dict[str, Any]] = mapped_column(JSONB)


class LagPlay(Base):
    """A lag play the watch found at one look: a book moved further from the app's number, the app did not.

    One row for each look that listed it, so the same pick can have several rows. Graded after the game.
    """

    __tablename__ = "lag_play"
    __table_args__ = (
        UniqueConstraint(
            "found_at", "sport", "home_team", "player_key", "stat", "side", name="uq_lag_play_look_pick"
        ),
        CheckConstraint("side IN ('over', 'under')", name="side"),
        CheckConstraint("result IN ('pending', 'won', 'lost', 'did_not_play', 'not_found')", name="result"),
    )

    id: Mapped[Id]
    found_at: Mapped[Timestamp] = mapped_column(index=True)
    sport: Mapped[str]
    home_team: Mapped[str]
    away_team: Mapped[str]
    starts_at: Mapped[Timestamp] = mapped_column(index=True)
    player: Mapped[str]
    player_key: Mapped[str]
    stat: Mapped[str]
    app: Mapped[str]
    side: Mapped[str]
    app_line: Mapped[Line]
    # What the app paid on each side when the play was found. Null when it was not saved or not offered.
    app_over_pays: Mapped[Multiplier | None]
    app_under_pays: Mapped[Multiplier | None]
    # The books that moved further from the app's number in this look: [[book, from, to], ...].
    moved: Mapped[list[Any]] = mapped_column(JSONB)
    # The books already past the app's number that did not move: [[book, number], ...].
    others: Mapped[list[Any]] = mapped_column(JSONB)
    # The books on the app's own number: [book, ...]. Null when it was not saved.
    same: Mapped[list[Any] | None] = mapped_column(JSONB)
    # watch, or rebuilt when the row was copied from the watch's printed report.
    origin: Mapped[str] = mapped_column(server_default="watch")
    actual_value: Mapped[int | None]
    result: Mapped[str] = mapped_column(server_default="pending")
    graded_at: Mapped[Timestamp | None]


class BoardImport(Base):
    """One reading of an app's board, whether or not any line had changed."""

    __tablename__ = "board_import"
    __table_args__ = (Index(None, "source_id", "imported_at"),)

    id: Mapped[Id]
    source_id: Mapped[int] = mapped_column(ForeignKey("source.id"))
    # What was read: the app and the sport. Each has its own history of lines.
    adapter: Mapped[str]
    file_name: Mapped[str | None]
    file_sha256: Mapped[str | None]
    imported_at: Mapped[Timestamp] = mapped_column(server_default=func.now())


class BoardLine(Base):
    """One app line, from the import that first saw it. Like PropSnapshot, a row is added only on a change."""

    __tablename__ = "board_line"
    __table_args__ = (
        # Named by hand: the generated name is over Postgres's 63-character limit.
        UniqueConstraint(
            "board_import_id",
            "player_alias_id",
            "stat_alias_id",
            "line",
            "game_id",
            name="uq_board_line_import_prop",
            postgresql_nulls_not_distinct=True,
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
    # The app took the line down before the game started.
    removed: Mapped[bool] = mapped_column(Boolean, server_default="false")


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
        CheckConstraint("funds IN ('cash', 'bonus')", name="funds"),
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
    # The app's cash or its bonus money. Null when not given.
    funds: Mapped[str | None]
    # Whether it passed the betting rules in slips.py when it was checked, and what it broke. Null when
    # unchecked.
    rules_passed: Mapped[bool | None]
    rule_problems: Mapped[str | None]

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
        CheckConstraint(
            "practice_pick_id IS NOT NULL OR (player_id IS NOT NULL AND stat_type_id IS NOT NULL)",
            name="identified",
        ),
    )

    id: Mapped[Id]
    slip_id: Mapped[int] = mapped_column(ForeignKey("slip.id", ondelete="CASCADE"))
    leg_no: Mapped[int] = mapped_column(SmallInteger)
    board_line_id: Mapped[int | None] = mapped_column(ForeignKey("board_line.id"), index=True)
    game_id: Mapped[int | None] = mapped_column(ForeignKey("game.id"), index=True)
    # The app pick in the practice log that this leg is, which `grade` grades.
    practice_pick_id: Mapped[int | None] = mapped_column(ForeignKey("practice_pick.id"), index=True)
    player_id: Mapped[int | None] = mapped_column(ForeignKey("player.id"), index=True)
    stat_type_id: Mapped[int | None] = mapped_column(ForeignKey("stat_type.id"))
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
