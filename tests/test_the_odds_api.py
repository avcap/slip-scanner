from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage
from slip_scanner.collector.the_odds_api import RATE_LIMIT_WAITS, TheOddsApi

KEY = "secret-key"
USAGE = {"x-requests-used": "12", "x-requests-remaining": "488", "x-requests-last": "1"}
# Shaped like the example in the API docs.
EVENT_ODDS = {
    "id": "g1",
    "bookmakers": [
        {
            "key": "pinnacle",
            "title": "Pinnacle",
            "markets": [
                {
                    "key": "player_points",
                    "last_update": "2026-12-16T22:00:00Z",
                    "outcomes": [
                        {"name": "Over", "description": "Player A", "price": -130, "point": 24.5},
                        {"name": "Under", "description": "Player A", "price": 100, "point": 24.5},
                        {"name": "Over", "description": "Player B", "price": 105, "point": 10},
                    ],
                }
            ],
        }
    ],
}


def provider(*responses):
    """A provider that replays `responses`, plus the requests it made and the sleeps it asked for."""
    queue, requests, sleeps = list(responses), [], []

    def handle(request):
        requests.append(request)
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    api = TheOddsApi(KEY, "basketball_nba", transport=httpx.MockTransport(handle), sleep=sleeps.append)
    return api, requests, sleeps


def test_games():
    event = {"id": "g1", "home_team": "H", "away_team": "A", "commence_time": "2026-12-17T00:10:00Z"}
    api, requests, _ = provider(httpx.Response(200, json=[event], headers=USAGE))
    starts_at = datetime(2026, 12, 17, 0, 10, tzinfo=UTC)
    assert api.games(datetime(2026, 12, 16, 15, tzinfo=UTC), starts_at) == [
        ScheduledGame("g1", "H", "A", starts_at)
    ]
    assert api.usage == Usage(used=12, remaining=488)
    assert requests[0].url.path == "/v4/sports/basketball_nba/events"
    assert requests[0].url.params["commenceTimeFrom"] == "2026-12-16T15:00:00Z"


def test_props_pairs_sides_and_keeps_one_sided_props():
    api, requests, _ = provider(httpx.Response(200, json=EVENT_ODDS, headers=USAGE))
    updated = datetime(2026, 12, 16, 22, tzinfo=UTC)
    common = {
        "book_key": "pinnacle",
        "book_name": "Pinnacle",
        "market": "player_points",
        "updated_at": updated,
    }
    assert api.props("g1", ["player_points"], ["pinnacle"]) == [
        PropQuote(player="Player A", line=Decimal("24.5"), over_price=-130, under_price=100, **common),
        PropQuote(player="Player B", line=Decimal("10"), over_price=105, under_price=None, **common),
    ]
    assert requests[0].url.path == "/v4/sports/basketball_nba/events/g1/odds"
    params = requests[0].url.params
    assert (params["markets"], params["bookmakers"], params["oddsFormat"]) == (
        "player_points",
        "pinnacle",
        "american",
    )


@pytest.mark.parametrize(("markets", "books", "cost"), [(1, 1, 1), (1, 10, 1), (1, 11, 2), (3, 2, 3)])
def test_props_cost(markets, books, cost):
    api, _, _ = provider()
    assert api.props_cost(["m"] * markets, ["b"] * books) == cost


def test_requests_are_spaced_out():
    api, _, sleeps = provider(*[httpx.Response(200, json={"bookmakers": []})] * 3)
    for _ in range(3):
        api.props("g1", ["player_points"], ["pinnacle"])
    assert sleeps == [1.0, 1.0]


def test_rate_limit_is_retried_then_given_up():
    api, _, sleeps = provider(httpx.Response(429), httpx.Response(200, json={"bookmakers": []}))
    assert api.props("g1", ["player_points"], ["pinnacle"]) == []
    assert sleeps == [RATE_LIMIT_WAITS[0]]

    api, requests, _ = provider(*[httpx.Response(429)] * 4)
    with pytest.raises(ProviderError) as caught:
        api.props("g1", ["player_points"], ["pinnacle"])
    assert caught.value.fatal
    assert len(requests) == 4


@pytest.mark.parametrize(
    ("response", "message", "fatal"),
    [
        (httpx.Response(401, json={"error_code": "INVALID_KEY"}), "HTTP 401 INVALID_KEY", True),
        (
            httpx.Response(401, json={"error_code": "OUT_OF_USAGE_CREDITS"}),
            "HTTP 401 OUT_OF_USAGE_CREDITS",
            True,
        ),
        (httpx.Response(404, json={"error_code": "EVENT_NOT_FOUND"}), "HTTP 404 EVENT_NOT_FOUND", False),
        (httpx.Response(502, text="<html>"), "HTTP 502", False),
        (httpx.ConnectTimeout(f"https://host/?apiKey={KEY}"), "Request failed: ConnectTimeout", True),
    ],
)
def test_errors_never_reveal_the_key(response, message, fatal):
    api, _, _ = provider(response)
    with pytest.raises(ProviderError) as caught:
        api.props("g1", ["player_points"], ["pinnacle"])
    assert (str(caught.value), caught.value.fatal) == (message, fatal)
    assert caught.value.__suppress_context__ or caught.value.__context__ is None


def test_markets_that_are_not_over_under_are_rejected():
    event = {
        "bookmakers": [
            {
                "key": "b",
                "title": "B",
                "markets": [
                    {
                        "key": "player_double_double",
                        "outcomes": [{"name": "Yes", "description": "Player A", "price": 200}],
                    }
                ],
            }
        ]
    }
    api, _, _ = provider(httpx.Response(200, json=event))
    with pytest.raises(ProviderError, match="not an over/under"):
        api.props("g1", ["player_double_double"], ["b"])
