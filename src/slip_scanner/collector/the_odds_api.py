"""The Odds API v4. Docs: https://the-odds-api.com/liveapi/guides/v4/"""

import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from typing import Any, Self

import httpx

from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage

BASE_URL = "https://api.the-odds-api.com/v4"
BOOKS_PER_REGION = 10  # Billing treats every 10 books as one region.
SECONDS_BETWEEN_REQUESTS = 1.0
RATE_LIMIT_WAITS = (2.0, 4.0, 8.0)


class TheOddsApi:
    key = "the_odds_api"

    def __init__(
        self,
        api_key: str,
        sport: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._sport = sport
        self._sleep = sleep
        self._client = httpx.Client(base_url=BASE_URL, timeout=15, transport=transport)
        self._requested = False
        self._usage: Usage | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._client.close()

    @property
    def usage(self) -> Usage | None:
        return self._usage

    def games(self, start: datetime, end: datetime) -> list[ScheduledGame]:
        events = self._get(
            f"/sports/{self._sport}/events",
            {"commenceTimeFrom": _format_time(start), "commenceTimeTo": _format_time(end)},
        )
        return [
            ScheduledGame(
                external_id=event["id"],
                home_team=event["home_team"],
                away_team=event["away_team"],
                starts_at=datetime.fromisoformat(event["commence_time"]),
            )
            for event in events
        ]

    def props(self, game_id: str, markets: Sequence[str], books: Sequence[str]) -> list[PropQuote]:
        event = self._get(
            f"/sports/{self._sport}/events/{game_id}/odds",
            {"markets": ",".join(markets), "bookmakers": ",".join(books), "oddsFormat": "american"},
        )
        return [
            quote
            for book in event["bookmakers"]
            for market in book["markets"]
            for quote in _parse_market(book, market)
        ]

    def props_cost(self, markets: Sequence[str], books: Sequence[str]) -> int:
        regions = -(-len(books) // BOOKS_PER_REGION)
        return len(markets) * regions

    def _get(self, path: str, params: dict[str, str]) -> Any:
        if self._requested:
            self._sleep(SECONDS_BETWEEN_REQUESTS)
        self._requested = True
        for wait in (*RATE_LIMIT_WAITS, None):
            try:
                response = self._client.get(path, params={"apiKey": self._api_key, **params})
            except httpx.HTTPError as error:
                # `from None`: the original exception carries the URL, and with it the API key.
                raise ProviderError(f"Request failed: {type(error).__name__}", fatal=True) from None
            self._record_usage(response)
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS or wait is None:
                break
            self._sleep(wait)
        if response.is_success:
            return response.json()
        raise ProviderError(
            f"HTTP {response.status_code} {_error_code(response)}".rstrip(),
            # Bad key, no credits, bad parameters and rate limiting would fail for every game.
            fatal=response.status_code in (401, 403, 422, 429),
        )

    def _record_usage(self, response: httpx.Response) -> None:
        used = response.headers.get("x-requests-used")
        remaining = response.headers.get("x-requests-remaining")
        if used is not None and remaining is not None:
            self._usage = Usage(used=int(float(used)), remaining=int(float(remaining)))


def _parse_market(book: dict[str, Any], market: dict[str, Any]) -> list[PropQuote]:
    prices: dict[tuple[str, Decimal], dict[str, int]] = {}
    for outcome in market["outcomes"]:
        if outcome["name"] not in ("Over", "Under") or "point" not in outcome:
            raise ProviderError(f"Market {market['key']} is not an over/under market", fatal=True)
        prop = (outcome["description"], Decimal(str(outcome["point"])))
        prices.setdefault(prop, {})[outcome["name"]] = int(outcome["price"])
    updated = market.get("last_update")
    return [
        PropQuote(
            book_key=book["key"],
            book_name=book["title"],
            market=market["key"],
            player=player,
            line=line,
            over_price=sides.get("Over"),
            under_price=sides.get("Under"),
            updated_at=datetime.fromisoformat(updated) if updated else None,
        )
        for (player, line), sides in prices.items()
    ]


def _format_time(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _error_code(response: httpx.Response) -> str:
    try:
        return str(response.json()["error_code"])
    except (ValueError, KeyError, TypeError):
        return ""
