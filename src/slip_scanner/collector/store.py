"""Collector reads and writes."""

from collections.abc import Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import Connection, Engine, func, select, update
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.collector.provider import PropQuote, ScheduledGame, Usage
from slip_scanner.db.models import (
    CollectorRun,
    Game,
    GameRead,
    PlayerAlias,
    PropSnapshot,
    Source,
    Sportsbook,
    StatAlias,
)
from slip_scanner.db.partitions import ensure_month_partition

_LOCK_KEY = 5_701_001  # Arbitrary; identifies the collector's advisory lock.
_PRICE_KEY = (
    PropSnapshot.sportsbook_id,
    PropSnapshot.player_alias_id,
    PropSnapshot.stat_alias_id,
    PropSnapshot.line,
)


class _PriceKey(NamedTuple):
    """One line of a game. The same columns as _PRICE_KEY, in the same order."""

    sportsbook_id: int
    player_alias_id: int
    stat_alias_id: int
    line: Decimal


class _LatestPrice(NamedTuple):
    id: int
    captured_at: datetime
    over_price: int | None
    under_price: int | None


@dataclass(frozen=True)
class SavedPrice:
    """A price as it was just read, and the saved row that holds it.

    The row is older than the reading when the price has not changed since.
    """

    game: ScheduledGame
    quote: PropQuote
    read_at: datetime
    snapshot_id: int
    snapshot_at: datetime

    @property
    def is_new(self) -> bool:
        return self.snapshot_at == self.read_at


@contextmanager
def collector_lock(engine: Engine, sport: str) -> Iterator[bool]:
    """Yield whether this process is the sport's only collector, so two runs never pay for the same game.

    The lock belongs to the database session. It needs a direct connection, not a transaction-mode pooler.
    """
    key = (_LOCK_KEY, func.hashtext(sport))
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        acquired = bool(connection.scalar(select(func.pg_try_advisory_lock(*key))))
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(select(func.pg_advisory_unlock(*key)))


def source_id(connection: Connection, key: str, kind: str = "odds_provider") -> int:
    connection.execute(insert(Source).values(key=key, kind=kind).on_conflict_do_nothing())
    return connection.execute(select(Source.id).where(Source.key == key)).scalar_one()


def collected_pulls(
    connection: Connection, source: int, games: Iterable[ScheduledGame], since: datetime
) -> set[tuple[str, str]]:
    """(game, pull) pairs that were read at or after `since`, and had prices."""
    rows = connection.execute(
        select(Game.external_id, CollectorRun.pull)
        .join(GameRead, GameRead.game_id == Game.id)
        .join(CollectorRun, CollectorRun.id == GameRead.collector_run_id)
        .where(
            Game.source_id == source,
            Game.external_id.in_([game.external_id for game in games]),
            GameRead.read_at >= since,
            GameRead.prices > 0,
        )
        .distinct()
    )
    return {(external_id, pull) for external_id, pull in rows}


def failed_runs(connection: Connection, limit: int) -> list[tuple[datetime, str, str]]:
    """When, from which source and why the newest failed reads failed, newest first.

    A run's reasons are one per line, and a failed game's line starts with the game.
    """
    rows = connection.execute(
        select(CollectorRun.started_at, Source.key, CollectorRun.error)
        .join(Source, Source.id == CollectorRun.source_id)
        .where(CollectorRun.error.is_not(None))
        .order_by(CollectorRun.started_at.desc(), CollectorRun.id.desc())
        .limit(limit)
    )
    return [(row.started_at, row.key, row.error) for row in rows]


def start_run(connection: Connection, source: int, pull: str, started_at: datetime) -> int:
    return connection.execute(
        insert(CollectorRun)
        .values(source_id=source, pull=pull, started_at=started_at)
        .returning(CollectorRun.id)
    ).scalar_one()


def finish_run(
    connection: Connection,
    run: int,
    *,
    requests: int,
    credits_used: int,
    usage: Usage | None,
    error: str | None,
) -> None:
    connection.execute(
        update(CollectorRun)
        .where(CollectorRun.id == run)
        .values(
            status="failed" if error else "succeeded",
            finished_at=func.clock_timestamp(),
            requests_made=requests,
            credits_used=credits_used,
            quota_remaining=usage.remaining if usage else None,
            error=error,
        )
    )


def save_prices(
    connection: Connection,
    *,
    run: int,
    source: int,
    game: ScheduledGame,
    quotes: Sequence[PropQuote],
    markets: Collection[str],
    books: Collection[str],
    read_at: datetime,
) -> list[SavedPrice]:
    """Save what changed since this game was last read. Returns every quote with the row that holds its price.

    `quotes` must be everything the source has for these markets and books, because a saved line that is not
    among them is recorded as taken down.
    """
    ensure_month_partition(connection, read_at)
    game_id = upsert_game(connection, source, game)
    connection.execute(
        insert(GameRead).values(collector_run_id=run, game_id=game_id, read_at=read_at, prices=len(quotes))
    )
    latest = _latest_prices(connection, game_id, markets, books)
    names = {quote.book_key: quote.book_name for quote in quotes}
    book_ids: dict[str, int] = {}
    if names:
        connection.execute(
            insert(Sportsbook).on_conflict_do_nothing(),
            [{"key": key, "name": name} for key, name in names.items()],
        )
        rows = connection.execute(select(Sportsbook.key, Sportsbook.id).where(Sportsbook.key.in_(names)))
        book_ids = {key: id_ for key, id_ in rows}
    players = alias_ids(connection, PlayerAlias, source, {quote.player for quote in quotes})
    stats = alias_ids(connection, StatAlias, source, {quote.market for quote in quotes})
    read = [
        (_PriceKey(book_ids[quote.book_key], players[quote.player], stats[quote.market], quote.line), quote)
        for quote in quotes
    ]

    held = {key: (price.id, price.captured_at) for key, price in latest.items()}
    changes: list[dict[str, object]] = [
        {
            **key._asdict(),
            "over_price": quote.over_price,
            "under_price": quote.under_price,
            "provider_updated_at": quote.updated_at,
            "removed": False,
        }
        for key, quote in read
        if key not in latest or latest[key][2:] != (quote.over_price, quote.under_price)
    ]
    for key in latest.keys() - {key for key, _ in read}:
        if latest[key][2:] != (None, None):
            changes.append(
                {
                    **key._asdict(),
                    "over_price": None,
                    "under_price": None,
                    "provider_updated_at": None,
                    "removed": True,
                }
            )
    if changes:
        added = connection.execute(
            insert(PropSnapshot).returning(PropSnapshot.id, *_PRICE_KEY),
            [{**row, "collector_run_id": run, "game_id": game_id, "captured_at": read_at} for row in changes],
        )
        held.update({_PriceKey(*row[1:]): (row[0], read_at) for row in added})
    return [SavedPrice(game, quote, read_at, *held[key]) for key, quote in read]


def _latest_prices(
    connection: Connection, game_id: int, markets: Collection[str], books: Collection[str]
) -> dict[_PriceKey, _LatestPrice]:
    """The last saved price of each line of a game, including lines that were taken down."""
    newest_first = func.row_number().over(
        partition_by=_PRICE_KEY, order_by=(PropSnapshot.captured_at.desc(), PropSnapshot.id.desc())
    )
    ranked = (
        select(
            *_PRICE_KEY,
            PropSnapshot.id,
            PropSnapshot.captured_at,
            PropSnapshot.over_price,
            PropSnapshot.under_price,
            newest_first.label("age"),
        )
        .join(Sportsbook, Sportsbook.id == PropSnapshot.sportsbook_id)
        .join(StatAlias, StatAlias.id == PropSnapshot.stat_alias_id)
        .where(
            PropSnapshot.game_id == game_id,
            Sportsbook.key.in_(books),
            StatAlias.raw_name.in_(markets),
        )
        .subquery()
    )
    rows = connection.execute(select(ranked).where(ranked.c.age == 1))
    return {_PriceKey(*row[:4]): _LatestPrice(*row[4:8]) for row in rows}


def upsert_game(connection: Connection, source: int, game: ScheduledGame) -> int:
    details = {"home_team": game.home_team, "away_team": game.away_team, "starts_at": game.starts_at}
    return connection.execute(
        insert(Game)
        .values(source_id=source, external_id=game.external_id, **details)
        .on_conflict_do_update(index_elements=["source_id", "external_id"], set_=details)
        .returning(Game.id)
    ).scalar_one()


def alias_ids(
    connection: Connection, alias: type[PlayerAlias] | type[StatAlias], source: int, names: set[str]
) -> dict[str, int]:
    """Alias ids by raw name. New names are added without a mapping, in order, so two runs cannot deadlock."""
    if not names:
        return {}
    connection.execute(
        insert(alias).on_conflict_do_nothing(),
        [{"source_id": source, "raw_name": name} for name in sorted(names)],
    )
    rows = connection.execute(
        select(alias.raw_name, alias.id).where(alias.source_id == source, alias.raw_name.in_(names))
    )
    return {raw_name: id_ for raw_name, id_ in rows}
