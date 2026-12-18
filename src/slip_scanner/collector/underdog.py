"""Underdog pick'em lines, from a public address that needs no login.

The address is undocumented, so it can change without notice. Underdog already refuses the older beta/v5 one.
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

URL = "https://api.underdogfantasy.com/v1/over_under_lines"
SPORT_IDS = {"basketball_nba": "NBA", "americanfootball_nfl": "NFL"}
SIDES = {"higher": "over", "lower": "under"}


class Underdog:
    key = "underdog"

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

    def lines(self) -> list[AppLine]:
        with httpx.Client(timeout=30, transport=self._transport) as client:
            response = get(client, URL, {"sport_id": self._sport_id}, self._sleep)
        try:
            return _parse_board(response.json())
        except (KeyError, TypeError, ValueError, ArithmeticError) as error:
            raise ProviderError(f"Underdog's format changed: {type(error).__name__} {error}") from error


def _parse_board(board: dict[str, Any]) -> list[AppLine]:
    players = {player["id"]: player for player in board["players"]}
    appearances = {appearance["id"]: appearance for appearance in board["appearances"]}
    games = {game["id"]: _parse_game(game) for game in board["games"]}
    lines = []
    for item in board["over_under_lines"]:
        if item["live_event"] or item["status"] == "suspended":
            continue
        multipliers = {
            SIDES[option["choice"]]: Decimal(option["payout_multiplier"])
            for option in item["options"]
            if option["status"] != "suspended"
        }
        if not multipliers:
            continue
        stat = item["over_under"]["appearance_stat"]
        appearance = appearances[stat["appearance_id"]]
        player = players[appearance["player_id"]]
        lines.append(
            AppLine(
                # Other match types have their own ids, which could collide with a game's.
                game=games[appearance["match_id"]] if appearance["match_type"] == "Game" else None,
                player=f"{player['first_name']} {player['last_name']}".strip(),
                stat=stat["stat"],
                line=Decimal(item["stat_value"]),
                over_multiplier=multipliers.get("over"),
                under_multiplier=multipliers.get("under"),
            )
        )
    return lines


def _parse_game(game: dict[str, Any]) -> ScheduledGame:
    away_team, home_team = game["full_team_names_title"].split(" @ ")
    return ScheduledGame(
        external_id=str(game["id"]),
        home_team=home_team,
        away_team=away_team,
        starts_at=datetime.fromisoformat(game["scheduled_at"]),
    )
