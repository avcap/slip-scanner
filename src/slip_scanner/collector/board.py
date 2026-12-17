"""Pick'em app lines: the interface every app implements, and how its lines are stored."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from sqlalchemy import Connection, Engine
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.collector import store
from slip_scanner.collector.provider import ProviderError, ScheduledGame
from slip_scanner.db.models import BoardImport, BoardLine, PlayerAlias, StatAlias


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

    def lines(self) -> list[AppLine]:
        """Every line open now, for games that have not started."""


@dataclass
class BoardResult:
    app: str
    lines: int = 0
    stored: int = 0
    error: str | None = None


def pull_boards(engine: Engine, apps: Iterable[PickemApp]) -> list[BoardResult]:
    """Store each app's current lines. One app failing does not stop the others."""
    results = []
    for app in apps:
        result = BoardResult(app.key)
        results.append(result)
        try:
            lines = app.lines()
        except ProviderError as error:
            result.error = str(error)
            continue
        result.lines = len(lines)
        if lines:
            with engine.begin() as connection:
                result.stored = _store_board(connection, app.key, lines)
    return results


def _store_board(connection: Connection, app: str, lines: Sequence[AppLine]) -> int:
    """Store one import and return how many lines it kept. A repeated player, stat and line is kept once."""
    source = store.source_id(connection, app, kind="pickem_app")
    board = connection.execute(
        insert(BoardImport).values(source_id=source, adapter=app).returning(BoardImport.id)
    ).scalar_one()
    games = {
        game: store.upsert_game(connection, source, game) for game in {line.game for line in lines} if game
    }
    players = store.alias_ids(connection, PlayerAlias, source, {line.player for line in lines})
    stats = store.alias_ids(connection, StatAlias, source, {line.stat for line in lines})
    stored = connection.execute(
        insert(BoardLine).on_conflict_do_nothing().returning(BoardLine.id),
        [
            {
                "board_import_id": board,
                "player_alias_id": players[line.player],
                "stat_alias_id": stats[line.stat],
                "game_id": games[line.game] if line.game else None,
                "line": line.line,
                "over_multiplier": line.over_multiplier,
                "under_multiplier": line.under_multiplier,
            }
            for line in lines
        ],
    )
    return len(stored.all())
