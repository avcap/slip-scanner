"""FanDuel's own prices, from the public address its website reads. No login.

The address is undocumented, so it can change without notice.
"""

import os
import re
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from decimal import Decimal
from types import TracebackType
from typing import Any, NamedTuple, Self

import httpx

from slip_scanner.collector.http import PublicSite
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage

BASE_URL = "https://api.sportsbook.fanduel.com/sbapi"
# The same for every visitor: the website's script contains it. It does not identify an account.
WEBSITE_KEY = "FhMFpcPWXMeyZxOx"
# FanDuel refuses requests that do not name a state. This is where the bets are placed.
STATE = os.environ.get("FANDUEL_STATE", "")


class Sport(NamedTuple):
    page: str
    competition: str


class Market(NamedTuple):
    tab: str
    market_type: re.Pattern[str]


SPORTS = {"basketball_nba": Sport("nba", "NBA"), "americanfootball_nfl": Sport("nfl", "NFL")}
# FanDuel letters the players in each NBA game: PLAYER_A_TOTAL_POINTS, PLAYER_B_TOTAL_POINTS. In the NFL it
# groups them by how high the line is: PLAYER_X_RUSHING_YARDS_HIGH. The ones with ALT are not over/unders.
MARKETS = {
    "player_points": Market("player-points", re.compile(r"PLAYER_[A-Z]+_TOTAL_POINTS")),
    "player_rebounds": Market("player-rebounds", re.compile(r"PLAYER_[A-Z]+_TOTAL_REBOUNDS")),
    "player_assists": Market("player-assists", re.compile(r"PLAYER_[A-Z]+_TOTAL_ASSISTS")),
    "player_points_rebounds_assists": Market(
        "player-combos", re.compile(r"PLAYER_[A-Z]+_TOTAL_POINTS_\+_REB_\+_AST")
    ),
    "player_threes": Market("player-threes", re.compile(r"PLAYER_[A-Z]+_TOTAL_MADE_3_POINT_FIELD_GOALS")),
    "player_steals": Market("player-defense", re.compile(r"PLAYER_[A-Z]+_TOTAL_STEALS")),
    "player_blocks": Market("player-defense", re.compile(r"PLAYER_[A-Z]+_TOTAL_BLOCKS")),
    "player_points_rebounds": Market("player-combos", re.compile(r"PLAYER_[A-Z]+_TOTAL_POINTS_\+_REBOUNDS")),
    "player_points_assists": Market("player-combos", re.compile(r"PLAYER_[A-Z]+_TOTAL_POINTS_\+_ASSISTS")),
    "player_rebounds_assists": Market(
        "player-combos", re.compile(r"PLAYER_[A-Z]+_TOTAL_REBOUNDS_\+_ASSISTS")
    ),
    "player_pass_yds": Market("passing-props", re.compile(r"PLAYER_[A-Z]+_PASSING_YARDS_(HIGH|MEDIUM|LOW)")),
    "player_pass_tds": Market(
        "passing-props", re.compile(r"PLAYER_[A-Z]+_PASSING_TOUCHDOWNS_(HIGH|MEDIUM|LOW)")
    ),
    "player_rush_yds": Market("rushing-props", re.compile(r"PLAYER_[A-Z]+_RUSHING_YARDS_(HIGH|MEDIUM|LOW)")),
    "player_receptions": Market("receiving-props", re.compile(r"PLAYER_[A-Z]+_RECEPTIONS_(HIGH|MEDIUM|LOW)")),
    "player_reception_yds": Market(
        "receiving-props", re.compile(r"PLAYER_[A-Z]+_RECEIVING_YARDS_(HIGH|MEDIUM|LOW)")
    ),
}


class FanDuel:
    key = "fanduel"
    usage: Usage | None = None

    def __init__(
        self,
        sport: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sport = sport
        self._sport = SPORTS[sport]
        self._site = PublicSite(
            "FanDuel",
            BASE_URL,
            headers={"X-Sportsbook-Region": STATE, "Accept": "application/json"},
            transport=transport,
            sleep=sleep,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._site.close()

    def games(self, start: datetime, end: datetime) -> list[ScheduledGame]:
        return [
            game
            for game in self._read(
                "content-managed-page",
                {"page": "CUSTOM", "customPageId": self._sport.page},
                self._parse_games,
            )
            if start <= game.starts_at <= end
        ]

    def props(self, game_id: str, markets: Sequence[str], books: Sequence[str]) -> list[PropQuote]:
        """`books` is not used: the only prices here are FanDuel's."""
        if unknown := set(markets) - set(MARKETS):
            raise ProviderError(f"No FanDuel market for {', '.join(sorted(unknown))}", fatal=True)
        tabs: dict[str, list[str]] = {}
        for name in markets:
            tabs.setdefault(MARKETS[name].tab, []).append(name)
        return [
            quote
            for tab, names in tabs.items()
            for quote in self._read(
                "event-page",
                {"eventId": game_id, "tab": tab},
                lambda page, names=names: [  # type: ignore[misc]
                    quote for name in names for quote in _parse_props(page, name)
                ],
            )
        ]

    def props_cost(self, markets: Sequence[str], books: Sequence[str]) -> int:
        return 0

    def _read[T](self, path: str, params: dict[str, str], parse: Callable[[Any], T]) -> T:
        return self._site.read(
            path,
            {**params, "_ak": WEBSITE_KEY, "timezone": "America/New_York"},
            lambda response: parse(response.json()),
        )

    def _parse_games(self, page: dict[str, Any]) -> list[ScheduledGame]:
        # The page also lists futures, awards and video-game leagues that use NBA team names.
        competitions = {
            item["competitionId"]
            for item in page["attachments"]["competitions"].values()
            if item["name"] == self._sport.competition
        }
        games = []
        for event in page["attachments"]["events"].values():
            if event["competitionId"] not in competitions or " @ " not in event["name"]:
                continue
            away_team, home_team = event["name"].split(" @ ")
            games.append(
                ScheduledGame(
                    external_id=str(event["eventId"]),
                    home_team=home_team,
                    away_team=away_team,
                    starts_at=datetime.fromisoformat(event["openDate"]),
                )
            )
        return games


def _parse_props(page: dict[str, Any], name: str) -> list[PropQuote]:
    quotes = []
    for market in page["attachments"].get("markets", {}).values():
        if not MARKETS[name].market_type.fullmatch(market["marketType"]):
            continue
        if market["inPlay"] or market["marketStatus"] != "OPEN":
            continue
        props = {(_player(runner), Decimal(str(runner["handicap"]))): None for runner in market["runners"]}
        [(player, line)] = props  # Both sides have to be the same player and line.
        prices = {
            runner["result"]["type"]: int(runner["winRunnerOdds"]["americanDisplayOdds"]["americanOddsInt"])
            for runner in market["runners"]
            if runner["runnerStatus"] == "ACTIVE"
        }
        if not prices:
            continue
        quotes.append(
            PropQuote(
                book_key="fanduel",
                book_name="FanDuel",
                market=name,
                player=player,
                line=line,
                over_price=prices.get("OVER"),
                under_price=prices.get("UNDER"),
                updated_at=None,
            )
        )
    return quotes


def _player(runner: dict[str, Any]) -> str:
    """`Deni Avdija Over` with result OVER is Deni Avdija."""
    suffix = f" {runner['result']['type'].capitalize()}"
    if suffix not in (" Over", " Under") or not runner["runnerName"].endswith(suffix):
        raise ValueError(f"unexpected side {runner['runnerName']!r}")
    return str(runner["runnerName"].removesuffix(suffix))
