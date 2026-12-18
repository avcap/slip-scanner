"""Sleeper Picks lines, from public addresses that need no login.

Sleeper documents its read-only API as open without a token, and asks for fewer than 1,000 calls a minute.
The address with the lines is not in that documentation, so it can change without notice. One answer has
every sport, and is cached for about 30 seconds.
"""

import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from slip_scanner.collector.board import AppLine
from slip_scanner.collector.http import get
from slip_scanner.collector.provider import ProviderError, ScheduledGame

BASE_URL = "https://api.sleeper.app"
SPORT_IDS = {"basketball_nba": "nba", "americanfootball_nfl": "nfl"}
# Games only have team codes.
TEAMS = {
    "nba": {
        "ATL": "Atlanta Hawks",
        "BKN": "Brooklyn Nets",
        "BOS": "Boston Celtics",
        "CHA": "Charlotte Hornets",
        "CHI": "Chicago Bulls",
        "CLE": "Cleveland Cavaliers",
        "DAL": "Dallas Mavericks",
        "DEN": "Denver Nuggets",
        "DET": "Detroit Pistons",
        "GSW": "Golden State Warriors",
        "HOU": "Houston Rockets",
        "IND": "Indiana Pacers",
        "LAC": "LA Clippers",
        "LAL": "Los Angeles Lakers",
        "MEM": "Memphis Grizzlies",
        "MIA": "Miami Heat",
        "MIL": "Milwaukee Bucks",
        "MIN": "Minnesota Timberwolves",
        "NOP": "New Orleans Pelicans",
        "NYK": "New York Knicks",
        "OKC": "Oklahoma City Thunder",
        "ORL": "Orlando Magic",
        "PHI": "Philadelphia 76ers",
        "PHX": "Phoenix Suns",
        "POR": "Portland Trail Blazers",
        "SAC": "Sacramento Kings",
        "SAS": "San Antonio Spurs",
        "TOR": "Toronto Raptors",
        "UTA": "Utah Jazz",
        "WAS": "Washington Wizards",
    },
    "nfl": {
        "ARI": "Arizona Cardinals",
        "ATL": "Atlanta Falcons",
        "BAL": "Baltimore Ravens",
        "BUF": "Buffalo Bills",
        "CAR": "Carolina Panthers",
        "CHI": "Chicago Bears",
        "CIN": "Cincinnati Bengals",
        "CLE": "Cleveland Browns",
        "DAL": "Dallas Cowboys",
        "DEN": "Denver Broncos",
        "DET": "Detroit Lions",
        "GB": "Green Bay Packers",
        "HOU": "Houston Texans",
        "IND": "Indianapolis Colts",
        "JAX": "Jacksonville Jaguars",
        "KC": "Kansas City Chiefs",
        "LAC": "Los Angeles Chargers",
        "LAR": "Los Angeles Rams",
        "LV": "Las Vegas Raiders",
        "MIA": "Miami Dolphins",
        "MIN": "Minnesota Vikings",
        "NE": "New England Patriots",
        "NO": "New Orleans Saints",
        "NYG": "New York Giants",
        "NYJ": "New York Jets",
        "PHI": "Philadelphia Eagles",
        "PIT": "Pittsburgh Steelers",
        "SEA": "Seattle Seahawks",
        "SF": "San Francisco 49ers",
        "TB": "Tampa Bay Buccaneers",
        "TEN": "Tennessee Titans",
        "WAS": "Washington Commanders",
    },
}


class Sleeper:
    key = "sleeper"

    def __init__(
        self,
        sport: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sport = sport
        self._sport_id = SPORT_IDS[sport]
        self._transport = transport
        self._sleep = sleep
        # Names by player id. Kept between readings, and read again when a new id shows up.
        self._names: dict[str, str] = {}

    def lines(self) -> list[AppLine]:
        with httpx.Client(timeout=30, transport=self._transport) as client:

            def read(path: str) -> Any:
                return get(client, f"{BASE_URL}/{path}", {}, self._sleep).json()

            try:
                board = [item for item in read("lines/available") if self._is_open(item)]
                games = {
                    game["game_id"]: _parse_game(game, TEAMS[self._sport_id])
                    for game in read("scores/lines_game_picker")
                    if game["sport"] == self._sport_id
                }
                if not {item["subject_id"] for item in board} <= self._names.keys():
                    players = read(f"players/{self._sport_id}").values()
                    self._names = {
                        player["player_id"]: f"{player['first_name']} {player['last_name']}".strip()
                        for player in players
                    }
                return [line for item in board for line in _parse_line(item, games, self._names)]
            except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError) as error:
                raise ProviderError(f"Sleeper's format changed: {type(error).__name__} {error}") from error

    def _is_open(self, item: dict[str, Any]) -> bool:
        return bool(
            item["sport"] == self._sport_id
            and item["subject_type"] == "player"
            and item["outcome_type"] == "over_under"
            and item["status"] == "active"
            and item["game_status"] == "pre_game"
        )


def _parse_game(game: dict[str, Any], teams: dict[str, str]) -> ScheduledGame:
    details = game["metadata"]
    return ScheduledGame(
        external_id=game["game_id"],
        home_team=teams[_team_code(details["home_team"])],
        away_team=teams[_team_code(details["away_team"])],
        starts_at=datetime.fromtimestamp(game["start_time"] / 1000, UTC),
    )


def _team_code(team: str | dict[str, str]) -> str:
    """The NFL has just the code, and the NBA has it among other details."""
    return team if isinstance(team, str) else team["team"]


def _parse_line(
    item: dict[str, Any], games: dict[str, ScheduledGame], names: dict[str, str]
) -> list[AppLine]:
    """Usually one line. Over and under become two when they are not on the same number.

    A multiplier is what the pick itself pays, like 1.78, and not a change to a normal payout.
    """
    sides: dict[Decimal, dict[str, Decimal]] = {}
    for option in item["options"]:
        if option["status"] == "active":
            line = Decimal(str(option["outcome_value"]))
            sides.setdefault(line, {})[option["outcome"]] = Decimal(option["payout_multiplier"])
    return [
        AppLine(
            game=games[item["game_id"]],
            player=names[item["subject_id"]],
            stat=item["wager_type"],
            line=line,
            over_multiplier=multipliers.get("over"),
            under_multiplier=multipliers.get("under"),
        )
        for line, multipliers in sides.items()
    ]
