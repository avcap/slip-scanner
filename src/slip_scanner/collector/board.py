"""Pick'em app lines: the interface every app implements, and how its lines are saved."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple, Protocol

from sqlalchemy import Connection, Engine, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.collector import store
from slip_scanner.collector.provider import ProviderError, ScheduledGame
from slip_scanner.db.models import BoardImport, BoardLine, Game, PlayerAlias, StatAlias


@dataclass(frozen=True)
class AppLine:
    """One prop on an app. A multiplier is None when the app does not offer that side, or never says."""

    game: ScheduledGame | None
    player: str
    stat: str
    line: Decimal
    over_multiplier: Decimal | None
    under_multiplier: Decimal | None


class PickemApp(Protocol):
    @property
    def key(self) -> str: ...

    @property
    def sport(self) -> str: ...

    def lines(self) -> list[AppLine]:
        """Every line open now, for games that have not started."""


@dataclass
class BoardResult:
    app: str
    # Every line on the board, once each.
    lines: list[AppLine] = field(default_factory=list)
    # The saved row that holds each line, from when it was first seen like this.
    row_ids: dict[AppLine, int] = field(default_factory=dict)
    # How many of them were new or had changed, so were saved.
    new_lines: int = 0
    error: str | None = None


def pull_boards(
    engine: Engine, apps: Iterable[PickemApp], *, clock: Callable[[], datetime]
) -> list[BoardResult]:
    """Read each app's current lines, and save what changed. One app failing does not stop the others."""
    results = []
    for app in apps:
        result = BoardResult(app.key)
        results.append(result)
        try:
            lines = app.lines()
        except ProviderError as error:
            result.error = str(error)
            continue
        unique: dict[tuple[ScheduledGame | None, str, str, Decimal], AppLine] = {}
        for line in lines:
            unique.setdefault((line.game, line.player, line.stat, line.line), line)
        result.lines = list(unique.values())
        with engine.begin() as connection:
            result.row_ids, result.new_lines = _save_board(connection, app, result.lines, clock())
    return results


class _LineKey(NamedTuple):
    player_alias_id: int
    stat_alias_id: int
    line: Decimal
    game_id: int | None


# The columns of _LineKey, in the same order.
_LINE_KEY = (BoardLine.player_alias_id, BoardLine.stat_alias_id, BoardLine.line, BoardLine.game_id)


class _SavedLine(NamedTuple):
    id: int
    # Both multipliers, and whether the line was taken down.
    values: tuple[Decimal | None, Decimal | None, bool]


def _save_board(
    connection: Connection, app: PickemApp, lines: Sequence[AppLine], read_at: datetime
) -> tuple[dict[AppLine, int], int]:
    """Save what changed since this app's board for this sport was last read.

    Returns the row that holds each line, and how many lines are new or different.
    """
    source = store.source_id(connection, app.key, kind="pickem_app")
    # One app's sports are read separately. A line of another sport is not on this board, but is not gone.
    adapter = f"{app.key}/{app.sport}"
    board = connection.execute(
        insert(BoardImport)
        .values(source_id=source, adapter=adapter, imported_at=read_at)
        .returning(BoardImport.id)
    ).scalar_one()
    games = {
        game: store.upsert_game(connection, source, game) for game in {line.game for line in lines} if game
    }
    players = store.alias_ids(connection, PlayerAlias, source, {line.player for line in lines})
    stats = store.alias_ids(connection, StatAlias, source, {line.stat for line in lines})
    keys = {
        line: _LineKey(
            players[line.player], stats[line.stat], line.line, games[line.game] if line.game else None
        )
        for line in lines
    }
    read = {
        key: (_as_saved(line.over_multiplier), _as_saved(line.under_multiplier), False)
        for line, key in keys.items()
    }
    latest = _latest_lines(connection, source, adapter, set(games.values()), read_at)
    row_ids = {key: saved.id for key, saved in latest.items() if read.get(key) == saved.values}
    changes = {key: values for key, values in read.items() if key not in row_ids}
    removed = {
        key: (None, None, True) for key, saved in latest.items() if key not in read and not saved.values[2]
    }
    if changes or removed:
        rows = connection.execute(
            insert(BoardLine).returning(BoardLine.id, *_LINE_KEY),
            [
                {
                    **key._asdict(),
                    "board_import_id": board,
                    "over_multiplier": over,
                    "under_multiplier": under,
                    "removed": gone,
                }
                for key, (over, under, gone) in (changes | removed).items()
            ],
        )
        row_ids |= {_LineKey(*row[1:]): row[0] for row in rows}
    return {line: row_ids[key] for line, key in keys.items()}, len(changes)


def _as_saved(multiplier: Decimal | None) -> Decimal | None:
    """Rounded like the database column, so a longer number does not look like a change every time."""
    return multiplier and multiplier.quantize(Decimal("0.001"), ROUND_HALF_UP)


def _latest_lines(
    connection: Connection, source: int, adapter: str, board_games: set[int], read_at: datetime
) -> dict[_LineKey, _SavedLine]:
    """The last saved state of each line this board could still have.

    That leaves out games that have started. Their lines all come down at the tip-off, which is not a change
    worth a row each.
    """
    upcoming = connection.scalars(select(Game.id).where(Game.source_id == source, Game.starts_at > read_at))
    games = board_games | set(upcoming)
    ranked = (
        select(
            *_LINE_KEY,
            BoardLine.id,
            BoardLine.over_multiplier,
            BoardLine.under_multiplier,
            BoardLine.removed,
            func.row_number().over(partition_by=_LINE_KEY, order_by=BoardLine.id.desc()).label("age"),
        )
        .join(BoardImport, BoardImport.id == BoardLine.board_import_id)
        .where(
            BoardImport.source_id == source,
            BoardImport.adapter == adapter,
            or_(BoardLine.game_id.in_(games), BoardLine.game_id.is_(None)),
        )
        .subquery()
    )
    rows = connection.execute(select(ranked).where(ranked.c.age == 1))
    return {_LineKey(*row[:4]): _SavedLine(row[4], (row[5], row[6], row[7])) for row in rows}
