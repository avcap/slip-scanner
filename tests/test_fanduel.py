from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from slip_scanner.collector.fanduel import STATE, FanDuel
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame

TIP = datetime(2026, 12, 18, 0, 10, tzinfo=UTC)
ALL = ["player_points", "player_rebounds", "player_assists", "player_points_rebounds_assists"]


def runner(side, price, *, player="Deni Avdija", line=25.5, status="ACTIVE"):
    return {
        "runnerName": f"{player} {side}",
        "handicap": line,
        "result": {"type": side.upper()},
        "runnerStatus": status,
        "winRunnerOdds": {"americanDisplayOdds": {"americanOddsInt": price}},
    }


def market(*runners, kind="PLAYER_A_TOTAL_POINTS", status="OPEN", live=False):
    return {"marketType": kind, "marketStatus": status, "inPlay": live, "runners": list(runners)}


def page(*markets):
    """Shaped like a real answer from 2026-12-16."""
    return httpx.Response(200, json={"attachments": {"markets": {str(i): m for i, m in enumerate(markets)}}})


def fanduel(*responses):
    queue, requests, sleeps = list(responses), [], []

    def handle(request):
        requests.append(request)
        return queue.pop(0)

    api = FanDuel("basketball_nba", transport=httpx.MockTransport(handle), sleep=sleeps.append)
    return api, requests, sleeps


def read(*markets):
    return fanduel(page(*markets))[0].props("1", ["player_points"], ["fanduel"])


def test_games_are_real_nba_games_in_the_window():
    def event(id_, name, competition=1, date="2026-12-18T00:10:00.000Z"):
        return {"eventId": id_, "name": name, "competitionId": competition, "openDate": date}

    events = [
        event(1, "Portland Trail Blazers @ Indiana Pacers"),
        event(2, "Atlanta Hawks @ Denver Nuggets", date="2026-12-18T02:10:00.000Z"),
        event(3, "DEN Nuggets (PRODIGY) @ CHA Hornets (OCEAN)", competition=2),
        event(4, "NBA Player Awards"),
    ]
    names = {1: "NBA", 2: "eBasketball H2H GG League 4x5 Mins"}
    body = {
        "attachments": {
            "competitions": {str(id_): {"competitionId": id_, "name": name} for id_, name in names.items()},
            "events": {str(item["eventId"]): item for item in events},
        }
    }
    api, requests, _ = fanduel(httpx.Response(200, json=body))
    assert api.games(datetime(2026, 12, 17, tzinfo=UTC), TIP) == [
        ScheduledGame("1", "Indiana Pacers", "Portland Trail Blazers", TIP)
    ]
    assert requests[0].headers["X-Sportsbook-Region"] == STATE
    assert requests[0].url.params["customPageId"] == "nba"


def test_each_stat_is_read_from_its_own_tab():
    kinds = ["POINTS", "REBOUNDS", "ASSISTS", "POINTS_+_REB_+_AST"]
    noise = [
        market(runner("Over", -110), runner("Under", -110), kind=kind)
        for kind in ("TOTAL_POINTS_(OVER/UNDER)", "TO_SCORE_10+_POINTS", "PLAYER_A_TOTAL_POINTS_+_ASSISTS")
    ]
    pages = [
        page(*noise, market(runner("Over", -114), runner("Under", 104), kind=f"PLAYER_B_TOTAL_{kind}"))
        for kind in kinds
    ]
    api, requests, sleeps = fanduel(*pages)
    assert api.props("7", ALL, ["fanduel"]) == [
        PropQuote("fanduel", "FanDuel", name, "Deni Avdija", Decimal("25.5"), -114, 104, None) for name in ALL
    ]
    assert [request.url.params["tab"] for request in requests] == [
        "player-points",
        "player-rebounds",
        "player-assists",
        "player-combos",
    ]
    assert sleeps == [1.0] * 3
    assert (api.props_cost(ALL, ["fanduel"]), api.usage) == (0, None)


def test_the_stats_only_fanduel_posts_are_read_from_their_tabs():
    names = {
        "player_threes": ("player-threes", "MADE_3_POINT_FIELD_GOALS"),
        "player_steals": ("player-defense", "STEALS"),
        "player_blocks": ("player-defense", "BLOCKS"),
        "player_points_rebounds": ("player-combos", "POINTS_+_REBOUNDS"),
        "player_points_assists": ("player-combos", "POINTS_+_ASSISTS"),
        "player_rebounds_assists": ("player-combos", "REBOUNDS_+_ASSISTS"),
    }
    # Every tab's page carries every kind, and the alternate lines, which are not over/unders.
    everything = [
        market(runner("Over", -120 - i), runner("Under", 100 + i), kind=f"PLAYER_AB_TOTAL_{kind}")
        for i, (_, kind) in enumerate(names.values())
    ]
    noise = [
        market(runner("Over 3.5", -400), runner("Over 4.5", -200), kind="PLAYER_A_ALT_TOTAL_PTS_+_REB"),
        market(runner("Over", -110), runner("Under", -110), kind="PLAYER_A_TOTAL_POINTS_+_REB_+_AST"),
    ]
    api, requests, _ = fanduel(*[page(*everything, *noise)] * 3)
    assert api.props("7", list(names), ["fanduel"]) == [
        PropQuote("fanduel", "FanDuel", name, "Deni Avdija", Decimal("25.5"), -120 - i, 100 + i, None)
        for i, name in enumerate(names)
    ]
    assert [request.url.params["tab"] for request in requests] == [
        "player-threes",
        "player-defense",
        "player-combos",
    ]


def test_a_game_without_props_yet_is_empty():
    assert read() == []
    assert fanduel(httpx.Response(200, json={"attachments": {}}))[0].props("1", ALL[:1], []) == []


def test_closed_and_live_markets_are_left_out():
    sides = [runner("Over", -110), runner("Under", -110)]
    closed = [runner("Over", -110, status="SUSPENDED"), runner("Under", -110, status="SUSPENDED")]
    assert read(market(*sides, status="SUSPENDED"), market(*sides, live=True), market(*closed)) == []


def test_a_suspended_side_has_no_price():
    [quote] = read(market(runner("Over", -110), runner("Under", -110, status="SUSPENDED")))
    assert (quote.over_price, quote.under_price) == (-110, None)


@pytest.mark.parametrize(
    "under",
    [
        runner("Under", -110, line=26.5),
        runner("Under", -110, player="Ja Morant"),
        runner("Yes", -110),
        {"runnerName": "Deni Avdija Under"},
    ],
)
def test_sides_that_do_not_match_are_reported(under):
    with pytest.raises(ProviderError, match="format changed"):
        read(market(runner("Over", -110), under))


def test_unknown_stats_are_rejected_before_any_request():
    api, requests, _ = fanduel()
    with pytest.raises(ProviderError, match="No FanDuel market for player_turnovers"):
        api.props("1", ["player_turnovers"], ["fanduel"])
    assert requests == []


@pytest.mark.parametrize(("status", "fatal"), [(400, True), (403, True), (404, False)])
def test_refusals_are_not_retried(status, fatal):
    api, requests, _ = fanduel(httpx.Response(status))
    with pytest.raises(ProviderError, match=f"HTTP {status}") as caught:
        api.props("1", ["player_points"], ["fanduel"])
    assert (caught.value.fatal, len(requests)) == (fatal, 1)
