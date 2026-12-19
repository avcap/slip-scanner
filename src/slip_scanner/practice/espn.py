"""Final NBA and NFL box scores, from the public address ESPN's website reads. No login.

The address is undocumented, so it can change without notice.
"""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from types import TracebackType
from typing import Any, Self

import httpx

from slip_scanner.collector.http import PublicSite

BASE_URL = "https://site.api.espn.com/apis/site/v2/sports"
PATHS = {"basketball_nba": "basketball/nba", "americanfootball_nfl": "football/nfl"}
GAME_ROSTERS_URL = "https://sports.core.api.espn.com/v2/sports/football/leagues/nfl"
# Where each market is in the NFL box score: the table, the column, and which side of a slash.
NFL_TABLES = {
    "passing": {
        "player_pass_yds": ("passingYards", 0),
        "player_pass_completions": ("completions/passingAttempts", 0),
        "player_pass_attempts": ("completions/passingAttempts", 1),
        "player_pass_tds": ("passingTouchdowns", 0),
        "player_pass_interceptions": ("interceptions", 0),
    },
    "rushing": {"player_rush_yds": ("rushingYards", 0), "player_rush_attempts": ("rushingAttempts", 0)},
    "receiving": {"player_receptions": ("receptions", 0), "player_reception_yds": ("receivingYards", 0)},
    "kicking": {"player_field_goals": ("fieldGoalsMade/fieldGoalAttempts", 0)},
}
NO_NFL_STATS = {market: 0 for columns in NFL_TABLES.values() for market in columns}
CALLED_OFF = {"STATUS_POSTPONED", "STATUS_CANCELED"}


class GameState(StrEnum):
    FINAL = "final"
    CALLED_OFF = "called_off"
    UNFINISHED = "unfinished"


@dataclass(frozen=True)
class GameResult:
    id: str
    home_team: str
    away_team: str
    starts_at: datetime
    state: GameState
    team_ids: tuple[str, ...]


@dataclass(frozen=True)
class PlayerResult:
    name: str
    played: bool
    # By market name. Empty for a player who did not play.
    stats: Mapping[str, int] = field(default_factory=dict)


class Espn:
    def __init__(
        self,
        sport: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._is_nfl = sport == "americanfootball_nfl"
        self._site = PublicSite("ESPN", f"{BASE_URL}/{PATHS[sport]}", transport=transport, sleep=sleep)
        self._game_rosters = PublicSite("ESPN", GAME_ROSTERS_URL, transport=transport, sleep=sleep)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._site.close()
        self._game_rosters.close()

    def games(self, day: date) -> list[GameResult]:
        """The games of one day, in New York time."""
        return self._site.read("scoreboard", {"dates": f"{day:%Y%m%d}"}, _parse_games)

    def players(self, game: GameResult) -> list[PlayerResult]:
        """Everyone in the box score. The NFL's has only players with a stat of some kind."""
        return self._site.read(
            "summary", {"event": game.id}, _parse_nfl_players if self._is_nfl else _parse_nba_players
        )

    def rosters(self, game: GameResult) -> list[PlayerResult]:
        """Everyone on either team today, for players who are missing from the box score.

        In the NBA that means they did not play. In the NFL they may have played without a catch or a carry,
        so the game's own list says whether they did.
        """
        players = []
        for team in game.team_ids:
            names = self._site.read(f"teams/{team}/roster", {}, _parse_roster)
            played = self._played(game, team) if self._is_nfl else set()
            players += [
                PlayerResult(name, True, NO_NFL_STATS) if id_ in played else PlayerResult(name, False)
                for id_, name in names.items()
            ]
        return players

    def _played(self, game: GameResult, team: str) -> set[str]:
        path = f"events/{game.id}/competitions/{game.id}/competitors/{team}/roster"
        return self._game_rosters.read(path, {}, _parse_game_roster)


def _parse_games(response: httpx.Response) -> list[GameResult]:
    games = []
    for event in response.json()["events"]:
        status = event["status"]["type"]
        if status["name"] in CALLED_OFF:
            state = GameState.CALLED_OFF
        else:
            state = GameState.FINAL if status["completed"] else GameState.UNFINISHED
        teams = {item["homeAway"]: item["team"] for item in event["competitions"][0]["competitors"]}
        games.append(
            GameResult(
                id=event["id"],
                home_team=teams["home"]["displayName"],
                away_team=teams["away"]["displayName"],
                starts_at=datetime.fromisoformat(event["date"]),
                state=state,
                team_ids=(teams["home"]["id"], teams["away"]["id"]),
            )
        )
    return games


def _teams(response: httpx.Response) -> list[dict[str, Any]]:
    teams: list[dict[str, Any]] = response.json()["boxscore"]["players"]
    if len(teams) != 2:
        raise ValueError(f"{len(teams)} teams in the box score")
    return teams


def _parse_nba_players(response: httpx.Response) -> list[PlayerResult]:
    return [
        _parse_nba_player(table["names"], row)
        for team in _teams(response)
        for table in team["statistics"]
        for row in table["athletes"]
    ]


def _parse_nba_player(names: list[str], row: dict[str, Any]) -> PlayerResult:
    name = row["athlete"]["displayName"]
    if row["didNotPlay"]:
        return PlayerResult(name, played=False)
    values = dict(zip(names, row["stats"], strict=True))
    points, rebounds, assists = (int(values[column]) for column in ("PTS", "REB", "AST"))
    # Threes are written as made-attempted: "1-8".
    threes, attempted = values["3PT"].split("-")
    int(attempted)
    return PlayerResult(
        name,
        played=True,
        stats={
            "player_points": points,
            "player_rebounds": rebounds,
            "player_assists": assists,
            "player_points_rebounds_assists": points + rebounds + assists,
            "player_threes": int(threes),
            "player_steals": int(values["STL"]),
            "player_blocks": int(values["BLK"]),
            "player_points_rebounds": points + rebounds,
            "player_points_assists": points + assists,
            "player_rebounds_assists": rebounds + assists,
        },
    )


def _parse_nfl_players(response: httpx.Response) -> list[PlayerResult]:
    """One result per player, from every table they are in. No catches, for example, counts as 0."""
    players = []
    for team in _teams(response):
        tables = {table["name"]: table for table in team["statistics"]}
        if missing := NFL_TABLES.keys() - tables.keys():
            raise ValueError(f"no {', '.join(sorted(missing))} in the box score")
        names: dict[str, str] = {}
        stats: dict[str, dict[str, int]] = {}
        for table_name, table in tables.items():
            for row in table["athletes"]:
                id_ = row["athlete"]["id"]
                names[id_] = row["athlete"]["displayName"]
                found = stats.setdefault(id_, dict(NO_NFL_STATS))
                values = dict(zip(table["keys"], row["stats"], strict=True))
                for market, (column, part) in NFL_TABLES.get(table_name, {}).items():
                    # "24/38" is 24 completions in 38 attempts.
                    found[market] = int(values[column].split("/")[part])
        players += [PlayerResult(name, True, stats[id_]) for id_, name in names.items()]
    return players


def _parse_roster(response: httpx.Response) -> dict[str, str]:
    """Names by player id. The NFL's are grouped by offense, defense and so on."""
    rows = response.json()["athletes"]
    players = [player for row in rows for player in row.get("items", [row])]
    if not players:
        raise ValueError("empty roster")
    return {player["id"]: player["displayName"] for player in players}


def _parse_game_roster(response: httpx.Response) -> set[str]:
    """The ids of the players who dressed and played."""
    entries = response.json()["entries"]
    if not entries:
        raise ValueError("empty game roster")
    return {str(entry["playerId"]) for entry in entries if entry["valid"] and not entry["didNotPlay"]}
