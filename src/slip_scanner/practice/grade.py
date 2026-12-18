"""Grade the practice log from final box scores."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Connection, Engine, and_, bindparam, func, select, update
from sqlalchemy.orm import InstrumentedAttribute

from slip_scanner.collector.provider import ProviderError
from slip_scanner.db.models import (
    BoardLine,
    Game,
    PlayerAlias,
    PracticeBet,
    PracticePick,
    PropSnapshot,
    StatAlias,
)
from slip_scanner.matching import SPORT_OF_MARKET, GameKey, game_key, player_key
from slip_scanner.practice.espn import GameResult, GameState, PlayerResult


class Results(Protocol):
    def games(self, day: date) -> list[GameResult]: ...

    def players(self, game: GameResult) -> list[PlayerResult]: ...

    def rosters(self, game: GameResult) -> list[PlayerResult]: ...


@dataclass
class GradeResult:
    games: int = 0
    bets: int = 0
    picks: int = 0
    # Players in neither the box score nor the rosters.
    not_found: list[str] = field(default_factory=list)
    # Games that started, but are not final or not listed yet.
    waiting: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Bet:
    """A book bet or an app pick. Both are graded by the same rules."""

    table: type[PracticeBet] | type[PracticePick]
    id: int
    side: str
    line: Decimal
    player: str
    stat: str


@dataclass(frozen=True)
class _Grade:
    result: str
    actual: int | None = None


def grade(
    engine: Engine, results: Mapping[str, Results], *, timezone: ZoneInfo, now: datetime
) -> GradeResult:
    """Grade every pending bet and app pick whose game is over, by its sport's results. Safe to run again."""
    outcome = GradeResult()
    with engine.connect() as connection:
        pending, names = _pending(connection, timezone, now)
    days: dict[tuple[str, date], dict[GameKey, GameResult]] = {}
    for key, bets in pending.items():
        sport = SPORT_OF_MARKET[bets[0].stat]
        try:
            if (sport, key.day) not in days:
                days[sport, key.day] = {
                    game_key(game.home_team, game.away_team, game.starts_at, timezone): game
                    for game in results[sport].games(key.day)
                }
            game = days[sport, key.day].get(key)
            if game is None or game.state is GameState.UNFINISHED:
                outcome.waiting.append(names[key])
                continue
            grades = _grade_game(results[sport], game, bets)
        except ProviderError as error:
            outcome.errors.append(f"{names[key]}: {error}")
            continue
        with engine.begin() as connection:
            _save(connection, grades)
        outcome.games += 1
        outcome.picks += sum(bet.table is PracticePick for bet in grades)
        outcome.bets += sum(bet.table is PracticeBet for bet in grades)
        outcome.not_found += sorted(
            {bet.player for bet in bets if grades[bet].result == "not_found"} - set(outcome.not_found)
        )
    return outcome


def _pending(
    connection: Connection, timezone: ZoneInfo, now: datetime
) -> tuple[dict[GameKey, list[_Bet]], dict[GameKey, str]]:
    priced = and_(
        PropSnapshot.id == PracticeBet.price_snapshot_id,
        PropSnapshot.captured_at == PracticeBet.price_captured_at,
    )
    bets: dict[GameKey, list[_Bet]] = defaultdict(list)
    names: dict[GameKey, str] = {}

    def add(
        table: type[PracticeBet] | type[PracticePick],
        price: ColumnElement[bool],
        game: InstrumentedAttribute[int] | InstrumentedAttribute[int | None],
        player: InstrumentedAttribute[int],
    ) -> None:
        query = select(
            table.id,
            table.side,
            PropSnapshot.line,
            PlayerAlias.raw_name.label("player"),
            StatAlias.raw_name.label("stat"),
            Game.home_team,
            Game.away_team,
            Game.starts_at,
        ).join(PropSnapshot, price)
        if table is PracticePick:
            query = query.join(BoardLine, BoardLine.id == PracticePick.board_line_id)
        rows = connection.execute(
            query.join(Game, Game.id == game)
            .join(PlayerAlias, PlayerAlias.id == player)
            .join(StatAlias, StatAlias.id == PropSnapshot.stat_alias_id)
            .where(table.result == "pending", Game.starts_at < now)
            .order_by(Game.starts_at, table.id)
        )
        for row in rows:
            key = game_key(row.home_team, row.away_team, row.starts_at, timezone)
            names.setdefault(key, f"{row.away_team} at {row.home_team}, {key.day:%b %-d}")
            bets[key].append(_Bet(table, row.id, row.side, row.line, row.player, row.stat))

    add(PracticeBet, priced, PropSnapshot.game_id, PropSnapshot.player_alias_id)
    # An app pick has the same line and stat as the fair price, under the fair book's name for the stat.
    add(PracticePick, fair_price(), BoardLine.game_id, BoardLine.player_alias_id)
    return bets, names


def fair_price() -> ColumnElement[bool]:
    """Joins an app pick to the fair price it was judged by."""
    return and_(
        PropSnapshot.id == PracticePick.fair_snapshot_id,
        PropSnapshot.captured_at == PracticePick.fair_captured_at,
    )


def _grade_game(results: Results, game: GameResult, bets: Iterable[_Bet]) -> dict[_Bet, _Grade]:
    if game.state is GameState.CALLED_OFF:
        return {bet: _Grade("void") for bet in bets}
    box: dict[str, list[PlayerResult]] = defaultdict(list)
    for player in results.players(game):
        box[player_key(player.name)].append(player)
    rosters: dict[str, list[PlayerResult]] | None = None
    grades = {}
    for bet in bets:
        found = box.get(player_key(bet.player), [])
        if not found:
            if rosters is None:
                rosters = defaultdict(list)
                for player in results.rosters(game):
                    rosters[player_key(player.name)].append(player)
            found = rosters.get(player_key(bet.player), [])
        if len(found) != 1:
            grades[bet] = _Grade("not_found")
        elif not found[0].played:
            grades[bet] = _Grade("void")
        else:
            actual = found[0].stats[bet.stat]
            grades[bet] = _Grade(_outcome(bet, actual), actual)
    return grades


def _outcome(bet: _Bet, actual: int) -> str:
    if actual == bet.line:
        return "push"
    return "won" if (actual > bet.line) == (bet.side == "over") else "lost"


def _save(connection: Connection, grades: dict[_Bet, _Grade]) -> None:
    for table in (PracticeBet, PracticePick):
        rows = [
            {"bet_id": bet.id, "outcome": item.result, "actual": item.actual}
            for bet, item in grades.items()
            if bet.table is table
        ]
        if rows:
            connection.execute(
                update(table.__table__)  # type: ignore[arg-type]
                .where(table.id == bindparam("bet_id"), table.result == "pending")
                .values(
                    result=bindparam("outcome"),
                    actual_value=bindparam("actual"),
                    graded_at=func.clock_timestamp(),
                ),
                rows,
            )
