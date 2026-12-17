"""FanDuel's own prices, from the public address its website reads. No login.

The address is undocumented, so it can change without notice.
"""

import re
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from decimal import Decimal
from types import TracebackType
from typing import Any, NamedTuple, Self

import httpx

from slip_scanner.collector.http import get
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage

BASE_URL = "https://api.sportsbook.fanduel.com/sbapi"
# The same for every visitor: the website's script contains it. It does not identify an account.
WEBSITE_KEY = "FhMFpcPWXMeyZxOx"
# FanDuel refuses requests that do not name a state. This is the one its website starts on.
STATE = "WV"
SECONDS_BETWEEN_REQUESTS = 1.0


class Sport(NamedTuple):
    page: str
    competition: str


class Market(NamedTuple):
    tab: str
    market_type: re.Pattern[str]


SPORTS = {"basketball_nba": Sport("nba", "NBA")}
# FanDuel letters the players in each game: PLAYER_A_TOTAL_POINTS, PLAYER_B_TOTAL_POINTS.
MARKETS = {
    "player_points": Market("player-points", re.compile(r"PLAYER_[A-Z]+_TOTAL_POINTS")),
    "player_rebounds": Market("player-rebounds", re.compile(r"PLAYER_[A-Z]+_TOTAL_REBOUNDS")),
    "player_assists": Market("player-assists", re.compile(r"PLAYER_[A-Z]+_TOTAL_ASSISTS")),
    "player_points_rebounds_assists": Market(
        "player-combos", re.compile(r"PLAYER_[A-Z]+_TOTAL_POINTS_\+_REB_\+_AST")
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
        self._sport = SPORTS[sport]
        self._sleep = sleep
        self._client = httpx.Client(
            timeout=30,
            transport=transport,
            headers={"X-Sportsbook-Region": STATE, "Accept": "application/json"},
        )
        self._requested = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._client.close()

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
        return [
            quote
            for name in markets
            for quote in self._read(
                "event-page",
                {"eventId": game_id, "tab": MARKETS[name].tab},
                lambda page, name=name: _parse_props(page, name),  # type: ignore[misc]
            )
        ]

    def props_cost(self, markets: Sequence[str], books: Sequence[str]) -> int:
        return 0

    def _read[T](self, path: str, params: dict[str, str], parse: Callable[[Any], T]) -> T:
        if self._requested:
            self._sleep(SECONDS_BETWEEN_REQUESTS)
        self._requested = True
        response = get(
            self._client,
            f"{BASE_URL}/{path}",
            {**params, "_ak": WEBSITE_KEY, "timezone": "America/New_York"},
            self._sleep,
        )
        try:
            return parse(response.json())
        except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError) as error:
            raise ProviderError(
                f"FanDuel's format changed: {type(error).__name__} {error}", fatal=True
            ) from error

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
