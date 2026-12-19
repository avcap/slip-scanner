"""Pinnacle's own prices, from the public address its website reads. No login.

The address is undocumented, so it can change without notice. Its answers are cached for about 15 minutes, so
a price can be that old: `updated_at` says when Pinnacle last refreshed it.
"""

import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Any, Self

import httpx

from slip_scanner.collector.http import PublicSite
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage

BASE_URL = "https://guest.api.arcadia.pinnacle.com/0.1"
LEAGUE_IDS = {"basketball_nba": 487, "americanfootball_nfl": 889}
UNITS = {
    "player_points": "Points",
    "player_rebounds": "Rebounds",
    "player_assists": "Assists",
    "player_points_rebounds_assists": "Pts & Rebs & Asts",
    "player_threes": "Threes Made",
    "player_pass_yds": "Passing Yards",
    "player_pass_completions": "Pass Completions",
    "player_pass_attempts": "Pass Attempts",
    "player_pass_tds": "Touchdown Passes",
    "player_pass_interceptions": "Interceptions",
    "player_rush_yds": "Rushing Yards",
    "player_rush_attempts": "Rush Attempts",
    "player_receptions": "Receptions",
    "player_reception_yds": "Receiving Yards",
    "player_field_goals": "Field Goals",
}
FULL_GAME = 0


class Pinnacle:
    key = "pinnacle"
    usage: Usage | None = None

    def __init__(
        self,
        sport: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sport = sport
        self._league_id = LEAGUE_IDS[sport]
        self._site = PublicSite("Pinnacle", BASE_URL, transport=transport, sleep=sleep)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._site.close()

    def games(self, start: datetime, end: datetime) -> list[ScheduledGame]:
        return [
            game
            for game in self._site.read(f"leagues/{self._league_id}/matchups", {}, _parse_games)
            if start <= game.starts_at <= end
        ]

    def props(self, game_id: str, markets: Sequence[str], books: Sequence[str]) -> list[PropQuote]:
        """`books` is not used: the only prices here are Pinnacle's."""
        if unknown := set(markets) - set(UNITS):
            raise ProviderError(f"No Pinnacle market for {', '.join(sorted(unknown))}", fatal=True)
        props = self._site.read(
            f"matchups/{game_id}/related", {}, lambda response: _parse_props(response, markets)
        )
        if not props:
            return []
        return self._site.read(
            f"matchups/{game_id}/markets/related/straight",
            {},
            lambda response: _parse_prices(response, props),
        )

    def props_cost(self, markets: Sequence[str], books: Sequence[str]) -> int:
        return 0

    def next_price_in(self, game_id: str) -> timedelta:
        """How long until Pinnacle replaces the copy of this game's prices that it hands out."""
        return self._site.read(f"matchups/{game_id}/markets/related/straight", {}, _time_left)


class _Prop:
    """A player and stat, with the side each price belongs to."""

    def __init__(self, special: Mapping[str, Any], market: str) -> None:
        suffix = f" Total {special['units']}"
        description = special["special"]["description"]
        if not description.endswith(suffix):
            raise ValueError(f"unexpected prop {description!r}")
        self.player = description.removesuffix(suffix)
        self.market = market
        self.sides = {item["id"]: item["name"] for item in special["participants"]}
        if set(self.sides.values()) != {"Over", "Under"}:
            raise ValueError(f"unexpected sides for {description!r}")


def _parse_games(response: httpx.Response) -> list[ScheduledGame]:
    games = []
    for item in response.json():
        # Props and futures are "special".
        if item["type"] != "matchup" or item["isLive"]:
            continue
        teams = {team["alignment"]: team["name"] for team in item["participants"]}
        games.append(
            ScheduledGame(
                external_id=str(item["id"]),
                home_team=teams["home"],
                away_team=teams["away"],
                starts_at=datetime.fromisoformat(item["startTime"]),
            )
        )
    return games


def _parse_props(response: httpx.Response, markets: Sequence[str]) -> dict[int, _Prop]:
    wanted = {UNITS[market]: market for market in markets}
    return {
        item["id"]: _Prop(item, wanted[item["units"]])
        for item in response.json()
        if item["type"] == "special"
        and item["special"]["category"] == "Player Props"
        and item["units"] in wanted
        and not item["isLive"]
    }


def _time_left(response: httpx.Response) -> timedelta:
    """The answer says how long a copy is kept, and how long this one has been."""
    kept = re.search(r"max-age=(\d+)", response.headers["Cache-Control"])
    if kept is None:
        raise ValueError("no max-age")
    return timedelta(seconds=max(int(kept[1]) - int(response.headers.get("Age", "0")), 0))


def _parse_prices(response: httpx.Response, props: Mapping[int, _Prop]) -> list[PropQuote]:
    refreshed = response.headers.get("Last-Modified")
    updated_at = parsedate_to_datetime(refreshed) if refreshed else None
    quotes = []
    for item in response.json():
        prop = props.get(item["matchupId"])
        if prop is None or item["type"] != "total" or item["period"] != FULL_GAME:
            continue
        if item.get("status", "open") != "open":
            continue
        [line] = {Decimal(str(price["points"])) for price in item["prices"]}  # Both sides share one line.
        prices = {prop.sides[price["participantId"]]: int(price["price"]) for price in item["prices"]}
        quotes.append(
            PropQuote(
                book_key="pinnacle",
                book_name="Pinnacle",
                market=prop.market,
                player=prop.player,
                line=line,
                over_price=prices.get("Over"),
                under_price=prices.get("Under"),
                updated_at=updated_at,
            )
        )
    return quotes
