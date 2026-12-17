"""Collector reads and writes."""

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import Connection, Engine, func, select, update
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.collector.provider import PropQuote, ScheduledGame, Usage
from slip_scanner.db.models import (
    CollectorRun,
    Game,
    PlayerAlias,
    PropSnapshot,
    Source,
    Sportsbook,
    StatAlias,
)
from slip_scanner.db.partitions import ensure_month_partition

_LOCK_KEY = 5_701_001  # Arbitrary; identifies the collector's advisory lock.


@contextmanager
def collector_lock(engine: Engine) -> Iterator[bool]:
    """Yield whether this process is the only collector, so two runs never pay for the same game.

    The lock belongs to the database session. It needs a direct connection, not a transaction-mode pooler.
    """
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        acquired = bool(connection.scalar(select(func.pg_try_advisory_lock(_LOCK_KEY))))
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(select(func.pg_advisory_unlock(_LOCK_KEY)))


def source_id(connection: Connection, key: str, kind: str = "odds_provider") -> int:
    connection.execute(insert(Source).values(key=key, kind=kind).on_conflict_do_nothing())
    return connection.execute(select(Source.id).where(Source.key == key)).scalar_one()


def collected_pulls(
    connection: Connection, source: int, games: Iterable[ScheduledGame], since: datetime
) -> set[tuple[str, str]]:
    """(game, pull) pairs that already have prices captured at or after `since`."""
    rows = connection.execute(
        select(Game.external_id, CollectorRun.pull)
        .join(PropSnapshot, PropSnapshot.game_id == Game.id)
        .join(CollectorRun, CollectorRun.id == PropSnapshot.collector_run_id)
        .where(
            Game.source_id == source,
            Game.external_id.in_([game.external_id for game in games]),
            PropSnapshot.captured_at >= since,
        )
        .distinct()
    )
    return {(external_id, pull) for external_id, pull in rows}


def start_run(connection: Connection, source: int, pull: str) -> int:
    return connection.execute(
        insert(CollectorRun).values(source_id=source, pull=pull).returning(CollectorRun.id)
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


def store_props(
    connection: Connection,
    *,
    run: int,
    source: int,
    game: ScheduledGame,
    quotes: Sequence[PropQuote],
    captured_at: datetime,
) -> None:
    ensure_month_partition(connection, captured_at)
    game_id = upsert_game(connection, source, game)
    books = {quote.book_key: quote.book_name for quote in quotes}
    connection.execute(
        insert(Sportsbook).on_conflict_do_nothing(),
        [{"key": key, "name": name} for key, name in books.items()],
    )
    book_ids = {
        key: id_
        for key, id_ in connection.execute(
            select(Sportsbook.key, Sportsbook.id).where(Sportsbook.key.in_(books))
        )
    }
    players = alias_ids(connection, PlayerAlias, source, {quote.player for quote in quotes})
    stats = alias_ids(connection, StatAlias, source, {quote.market for quote in quotes})
    connection.execute(
        insert(PropSnapshot),
        [
            {
                "collector_run_id": run,
                "sportsbook_id": book_ids[quote.book_key],
                "game_id": game_id,
                "player_alias_id": players[quote.player],
                "stat_alias_id": stats[quote.market],
                "line": quote.line,
                "over_price": quote.over_price,
                "under_price": quote.under_price,
                "captured_at": captured_at,
                "provider_updated_at": quote.updated_at,
            }
            for quote in quotes
        ],
    )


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
    """Alias ids by raw name. New names are added without a mapping."""
    connection.execute(
        insert(alias).on_conflict_do_nothing(), [{"source_id": source, "raw_name": name} for name in names]
    )
    rows = connection.execute(
        select(alias.raw_name, alias.id).where(alias.source_id == source, alias.raw_name.in_(names))
    )
    return {raw_name: id_ for raw_name, id_ in rows}
