"""Move old rows from the live database to the archive: copy them, compare the copy, and only then delete.

A row is old when its game started before the cut-off. So everything about one game moves together, and the
last price of a game that is still to come never does. Each run moves whatever is old by then, so a missed
night is made up by the next one. It can stop at any point: copying again changes nothing, and nothing is
deleted from the live database unless the archive has been read back and is the same.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    Row,
    Select,
    Table,
    and_,
    delete,
    exists,
    func,
    select,
    text,
    true,
    tuple_,
)

from slip_scanner.db.models import (
    Base,
    BoardImport,
    BoardLine,
    CollectorRun,
    Game,
    GameRead,
    Player,
    PlayerAlias,
    PracticeBet,
    PracticePick,
    PropSnapshot,
    SlipLeg,
    SlipLegQuote,
    Source,
    Sportsbook,
    StatAlias,
    StatType,
)
from slip_scanner.db.partitions import drop_empty_partitions, ensure_month_partition

BATCH_SIZE = 5_000
# Small tables that the moved rows point to. They are copied in full and stay in the live database.
REFERENCE_TABLES = (Source, Sportsbook, Player, StatType, Game, PlayerAlias, StatAlias)

Rows = Sequence[Row[Any]]


class ArchiveError(Exception):
    """The archive cannot be trusted, so nothing more was deleted."""


@dataclass
class MovedTable:
    name: str
    # Rows that are in the archive and were read back the same.
    matched: int = 0
    deleted: int = 0


@dataclass(frozen=True)
class _Move:
    table: Table
    is_old: ColumnElement[bool]
    # Whether no other live row needs it any more.
    is_free: ColumnElement[bool]


def move_old_rows(live: Engine, archive: Engine, *, before: datetime, delete_live: bool) -> list[MovedTable]:
    """Copy and compare every row older than `before`. `delete_live` then also deletes them from `live`."""
    _check_databases(live, archive)
    with live.connect() as source, archive.begin() as target:
        for model in REFERENCE_TABLES:
            for rows in _batches(source, _table(model), true()):
                _copy(target, _table(model), rows)

    moves = _moves(before)
    for move in moves:
        with live.connect() as source:
            for rows in _batches(source, move.table, move.is_old):
                with archive.begin() as target:
                    _copy(target, move.table, rows)

    # The other way round, so a row goes after the rows that point to it.
    moved = [_compare_and_delete(live, archive, move, delete_live) for move in reversed(moves)]
    if delete_live:
        _free_space(live, moves, before)
    return moved


def _moves(before: datetime) -> list[_Move]:
    """What to move, with each table after the ones it points to."""
    old_game = select(Game.id).where(Game.starts_at < before)
    old_run = select(CollectorRun.id).where(CollectorRun.started_at < before)
    old_import = select(BoardImport.id).where(BoardImport.imported_at < before)
    old_price = select(PropSnapshot.id, PropSnapshot.captured_at).where(
        PropSnapshot.game_id.in_(old_game), PropSnapshot.collector_run_id.in_(old_run)
    )
    price_key = tuple_(PropSnapshot.id, PropSnapshot.captured_at)
    rated_price = tuple_(PracticeBet.price_snapshot_id, PracticeBet.price_captured_at)
    fair_price = tuple_(PracticeBet.fair_snapshot_id, PracticeBet.fair_captured_at)
    pick_price = tuple_(PracticePick.fair_snapshot_id, PracticePick.fair_captured_at)
    old_line = and_(
        BoardLine.board_import_id.in_(old_import),
        BoardLine.game_id.is_(None) | BoardLine.game_id.in_(old_game),
    )
    slip_price = tuple_(SlipLegQuote.prop_snapshot_id, SlipLegQuote.snapshot_captured_at)
    return [
        _Move(
            _table(CollectorRun),
            CollectorRun.started_at < before,
            and_(
                ~exists().where(PropSnapshot.collector_run_id == CollectorRun.id),
                ~exists().where(GameRead.collector_run_id == CollectorRun.id),
            ),
        ),
        _Move(
            _table(GameRead),
            and_(GameRead.game_id.in_(old_game), GameRead.collector_run_id.in_(old_run)),
            true(),
        ),
        _Move(
            _table(BoardImport),
            BoardImport.imported_at < before,
            ~exists().where(BoardLine.board_import_id == BoardImport.id),
        ),
        _Move(
            _table(PropSnapshot),
            price_key.in_(old_price),
            and_(
                ~exists().where(rated_price == price_key),
                ~exists().where(fair_price == price_key),
                ~exists().where(pick_price == price_key),
                ~exists().where(slip_price == price_key),
            ),
        ),
        _Move(
            _table(BoardLine),
            old_line,
            and_(
                ~exists().where(SlipLeg.board_line_id == BoardLine.id),
                ~exists().where(PracticePick.board_line_id == BoardLine.id),
            ),
        ),
        _Move(
            _table(PracticeBet),
            # A bet that is still waiting for its result stays, along with its prices.
            and_(PracticeBet.result != "pending", rated_price.in_(old_price), fair_price.in_(old_price)),
            true(),
        ),
        _Move(
            _table(PracticePick),
            and_(
                PracticePick.result != "pending",
                PracticePick.board_line_id.in_(select(BoardLine.id).where(old_line)),
                pick_price.in_(old_price),
            ),
            true(),
        ),
    ]


def _check_databases(live: Engine, archive: Engine) -> None:
    if live.url.set(query={}) == archive.url.set(query={}):
        raise ArchiveError("The live database and the archive are the same database")
    versions = []
    for engine in (live, archive):
        with engine.connect() as connection:
            versions.append(connection.scalar(text("SELECT version_num FROM alembic_version")))
    if versions[0] != versions[1]:
        raise ArchiveError(
            f"The live database is at migration {versions[0]} and the archive at {versions[1]}. "
            "Run the migrations on both first"
        )


def _batches(connection: Connection, table: Table, condition: ColumnElement[bool]) -> Iterator[Rows]:
    """The matching rows in primary key order, a few thousand at a time."""
    last: Row[Any] | None = None
    while rows := connection.execute(_next_batch(table, condition, last)).all():
        yield rows
        last = rows[-1]


def _next_batch(table: Table, condition: ColumnElement[bool], last: Row[Any] | None) -> Select[Any]:
    query = select(table).where(condition).order_by(*table.primary_key).limit(BATCH_SIZE)
    return query if last is None else query.where(tuple_(*table.primary_key) > tuple_(*_key(table, last)))


def _copy(archive: Connection, table: Table, rows: Rows) -> None:
    """Insert rows with their ids. Rows that are already there are brought up to date."""
    if table is _table(PropSnapshot):
        for month in {
            (row.captured_at.year, row.captured_at.month): row.captured_at for row in rows
        }.values():
            ensure_month_partition(archive, month)
    names = [column.name for column in table.columns]
    key = [column.name for column in table.primary_key]
    updates = ", ".join(f"{name} = excluded.{name}" for name in names if name not in key)
    # The names come from the models. SQLAlchemy has no way to say OVERRIDING SYSTEM VALUE.
    archive.execute(
        text(
            f"INSERT INTO {table.name} ({', '.join(names)}) OVERRIDING SYSTEM VALUE "
            f"VALUES ({', '.join(f':{name}' for name in names)}) "
            f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET {updates} "
            f"WHERE {table.name}.* IS DISTINCT FROM excluded.*"
        ),
        [dict(row._mapping) for row in rows],
    )


def _compare_and_delete(live: Engine, archive: Engine, move: _Move, delete_live: bool) -> MovedTable:
    result, table, key = MovedTable(move.table.name), move.table, tuple_(*move.table.primary_key)
    condition = and_(move.is_old, move.is_free) if delete_live else move.is_old
    last: Row[Any] | None = None
    while True:
        # One transaction per batch, with the rows locked: what is deleted is exactly what was compared.
        with live.begin() as source:
            query = _next_batch(table, condition, last)
            rows = source.execute(query.with_for_update() if delete_live else query).all()
            if not rows:
                return result
            last, keys = rows[-1], [_key(table, row) for row in rows]
            with archive.connect() as target:
                copies = target.execute(select(table).where(key.in_(keys)).order_by(*table.primary_key)).all()
            if [tuple(row) for row in rows] != [tuple(copy) for copy in copies]:
                raise ArchiveError(f"{table.name}: the copy is not the same as the live rows")
            result.matched += len(rows)
            if delete_live:
                result.deleted += source.execute(delete(table).where(key.in_(keys))).rowcount


def _free_space(live: Engine, moves: Sequence[_Move], before: datetime) -> None:
    """Make the space of the deleted rows available again."""
    with live.begin() as connection:
        drop_empty_partitions(connection, before)
    tables = ", ".join(move.table.name for move in moves)
    with live.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text(f"VACUUM (ANALYZE) {tables}"))


def database_size(engine: Engine) -> int:
    with engine.connect() as connection:
        size: int = connection.execute(select(func.pg_database_size(func.current_database()))).scalar_one()
        return size


def _key(table: Table, row: Row[Any]) -> tuple[Any, ...]:
    return tuple(row._mapping[column] for column in table.primary_key)


def _table(model: type[Base]) -> Table:
    table = model.__table__
    assert isinstance(table, Table)
    return table
