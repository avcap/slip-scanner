"""PrizePicks standard lines, from a public address that needs no login.

The address is undocumented, so it can change without notice. It sends the whole league in one answer and
refuses several requests in a row, so read it once per pull.
"""

import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx

from slip_scanner.collector.board import AppLine
from slip_scanner.collector.http import get
from slip_scanner.collector.provider import ProviderError, ScheduledGame

URL = "https://partner-api.prizepicks.com/projections"
LEAGUE_IDS = {"basketball_nba": "7", "americanfootball_nfl": "9"}


class PrizePicks:
    key = "prizepicks"

    def __init__(
        self,
        sport: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sport = sport
        self._league_id = LEAGUE_IDS[sport]
        self._transport = transport
        self._sleep = sleep

    def lines(self) -> list[AppLine]:
        params = {"league_id": self._league_id, "single_stat": "true", "per_page": "1000"}
        with httpx.Client(timeout=30, transport=self._transport) as client:
            response = get(client, URL, params, self._sleep)
        try:
            return _parse_board(response.json())
        except (KeyError, TypeError, ValueError, ArithmeticError) as error:
            raise ProviderError(f"PrizePicks' format changed: {type(error).__name__} {error}") from error


def _parse_board(board: dict[str, Any]) -> list[AppLine]:
    """The standard lines.

    Goblins and demons are easier and harder copies of a line. They pay differently, and PrizePicks does not
    say how much, so they cannot be priced. No line carries a multiplier.
    """
    if board["meta"]["total_pages"] > 1:
        raise ValueError("the board no longer fits in one answer")
    included = {(item["type"], item["id"]): item for item in board["included"]}

    def related(item: dict[str, Any], name: str) -> dict[str, Any]:
        link = item["relationships"][name]["data"]
        found: dict[str, Any] = included[link["type"], link["id"]]
        return found

    def team(game: dict[str, Any], side: str) -> str:
        details = related(game, f"{side}_team_data")["attributes"]
        return f"{details['market']} {details['name']}"

    lines = []
    for item in board["data"]:
        details = item["attributes"]
        if (
            details["odds_type"] != "standard"
            or details["is_promo"]
            or details["is_live"]
            or details["in_game"]
        ):
            continue
        game = related(item, "game")
        # A part of a game has the same stat name as the full game, so the part goes into the name.
        part = related(item, "duration")["attributes"]["name"]
        lines.append(
            AppLine(
                game=ScheduledGame(
                    external_id=game["id"],
                    home_team=team(game, "home"),
                    away_team=team(game, "away"),
                    starts_at=datetime.fromisoformat(game["attributes"]["start_time"]),
                ),
                player=related(item, "new_player")["attributes"]["name"],
                stat=details["stat_type"] if part == "Full" else f"{details['stat_type']} ({part})",
                line=Decimal(str(details["line_score"])),
                over_multiplier=None,
                under_multiplier=None,
            )
        )
    return lines
