from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from slip_scanner.collector.pinnacle import Pinnacle
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame

TIP = datetime(2026, 12, 18, 0, 10, tzinfo=UTC)
REFRESHED = "Thu, 17 Dec 2026 06:38:28 GMT"
ALL = ["player_points", "player_rebounds", "player_assists", "player_points_rebounds_assists"]


def matchup(id_=1, *, live=False, start="2026-12-18T00:10:00Z"):
    teams = [("home", "Indiana Pacers"), ("away", "Portland Trail Blazers")]
    return {
        "id": id_,
        "type": "matchup",
        "isLive": live,
        "startTime": start,
        "participants": [{"alignment": side, "name": name} for side, name in teams],
    }


def prop(id_, units="Points", *, player="Deni Avdija", category="Player Props", live=False, **changes):
    return {
        "id": id_,
        "type": "special",
        "isLive": live,
        "units": units,
        "special": {"category": category, "description": f"{player} Total {units}"},
        "participants": [{"id": id_ * 10, "name": "Over"}, {"id": id_ * 10 + 1, "name": "Under"}],
        **changes,
    }


def price(id_, over=-115, under=-105, *, line=25.5, under_line=None, **changes):
    return {
        "matchupId": id_,
        "type": "total",
        "period": 0,
        "prices": [
            {"participantId": id_ * 10 + 1, "points": under_line or line, "price": under},
            {"participantId": id_ * 10, "points": line, "price": over},
        ],
        **changes,
    }


def pinnacle(*bodies):
    """Answers shaped like real ones from 2026-12-17."""
    queue, requests, sleeps = list(bodies), [], []

    def handle(request):
        requests.append(request)
        body = queue.pop(0)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, json=body, headers={"Last-Modified": REFRESHED})

    api = Pinnacle("basketball_nba", transport=httpx.MockTransport(handle), sleep=sleeps.append)
    return api, requests, sleeps


def read(props, prices, markets=ALL):
    return pinnacle(props, prices)[0].props("1", markets, ["pinnacle"])


def test_games_in_the_window_that_have_not_started():
    future = {"id": 3, "type": "special", "isLive": False, "special": {"category": "Futures"}}
    late = matchup(4, start="2026-12-19T00:10:00Z")
    api, requests, _ = pinnacle([matchup(), matchup(2, live=True), future, late])
    assert api.games(datetime(2026, 12, 17, tzinfo=UTC), TIP) == [
        ScheduledGame("1", "Indiana Pacers", "Portland Trail Blazers", TIP)
    ]
    assert requests[0].url.path == "/0.1/leagues/487/matchups"


def test_each_stat_with_both_prices_and_the_time_pinnacle_refreshed_them():
    units = ["Points", "Rebounds", "Assists", "Pts & Rebs & Asts"]
    props = [prop(id_, name) for id_, name in enumerate(units, 2)]
    api, requests, sleeps = pinnacle([matchup(), *props], [price(id_) for id_ in range(2, 6)])
    refreshed = datetime(2026, 12, 17, 6, 38, 28, tzinfo=UTC)
    assert api.props("1", ALL, ["pinnacle"]) == [
        PropQuote("pinnacle", "Pinnacle", name, "Deni Avdija", Decimal("25.5"), -115, -105, refreshed)
        for name in ALL
    ]
    assert [request.url.path for request in requests] == [
        "/0.1/matchups/1/related",
        "/0.1/matchups/1/markets/related/straight",
    ]
    assert (sleeps, api.props_cost(ALL, []), api.usage) == ([1.0], 0, None)


def test_threes_are_read_when_asked_for():
    quotes = read([prop(2), prop(3, "Threes Made")], [price(2), price(3, line=2.5)], ["player_threes"])
    refreshed = datetime(2026, 12, 17, 6, 38, 28, tzinfo=UTC)
    assert quotes == [
        PropQuote(
            "pinnacle", "Pinnacle", "player_threes", "Deni Avdija", Decimal("2.5"), -115, -105, refreshed
        )
    ]


def test_only_the_requested_stats_are_returned():
    quotes = read([prop(2), prop(3, "Threes Made"), prop(4, "Assists")], [price(2), price(4)], ALL[:1])
    assert [quote.market for quote in quotes] == ["player_points"]


def test_a_game_without_props_yet_needs_no_second_request():
    api, requests, _ = pinnacle([matchup(), prop(2, category="Futures")])
    assert (api.props("1", ALL, []), len(requests)) == ([], 1)


@pytest.mark.parametrize(
    "change", [{"status": "closed"}, {"period": 1}, {"type": "moneyline"}, {"matchupId": 99}]
)
def test_other_prices_are_left_out(change):
    assert read([prop(2)], [price(2, **change)]) == []


def test_live_props_are_left_out():
    assert read([prop(2, live=True)], []) == []


def test_one_priced_side():
    one = price(2)
    one["prices"].pop(0)
    [quote] = read([prop(2)], [one])
    assert (quote.over_price, quote.under_price) == (-115, None)


@pytest.mark.parametrize(
    ("props", "prices"),
    [
        ([prop(2)], [price(2, under_line=26.5)]),
        ([prop(2, special={"category": "Player Props", "description": "Deni Avdija Points"})], []),
        ([prop(2, participants=[{"id": 20, "name": "Yes"}, {"id": 21, "name": "No"}])], []),
        ([{"type": "special"}], []),
    ],
)
def test_a_changed_format_is_reported(props, prices):
    with pytest.raises(ProviderError, match="Pinnacle's format changed"):
        read(props, prices)


def test_unknown_stats_are_rejected_before_any_request():
    api, requests, _ = pinnacle()
    with pytest.raises(ProviderError, match="No Pinnacle market for player_steals"):
        api.props("1", ["player_steals"], [])
    assert requests == []


def test_a_refusal_is_not_retried():
    api, requests, _ = pinnacle(httpx.Response(403))
    with pytest.raises(ProviderError, match="HTTP 403"):
        api.games(TIP, TIP)
    assert len(requests) == 1
