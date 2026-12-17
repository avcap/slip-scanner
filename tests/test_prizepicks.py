from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from slip_scanner.collector.board import AppLine
from slip_scanner.collector.prizepicks import PrizePicks
from slip_scanner.collector.provider import ProviderError, ScheduledGame

GAME = ScheduledGame("9", "Indiana Pacers", "Portland Trail Blazers", datetime(2026, 12, 18, 0, tzinfo=UTC))


def link(kind, id_):
    return {"data": {"type": kind, "id": id_}}


def line(stat="Points", value=25.5, *, duration="11", **changes):
    details = {"odds_type": "standard", "is_promo": False, "is_live": False, "in_game": False}
    return {
        "attributes": {"stat_type": stat, "line_score": value, **details, **changes},
        "relationships": {
            "game": link("game", "9"),
            "new_player": link("new_player", "p1"),
            "duration": link("duration", duration),
        },
    }


def board(*lines, pages=1):
    """Shaped like a real answer from 2026-12-17."""
    return {
        "meta": {"current_page": 1, "total_pages": pages},
        "data": list(lines),
        "included": [
            {"type": "new_player", "id": "p1", "attributes": {"name": "Deni Avdija"}},
            {"type": "duration", "id": "11", "attributes": {"name": "Full"}},
            {"type": "duration", "id": "12", "attributes": {"name": "1st Half"}},
            {"type": "team", "id": "1", "attributes": {"market": "Indiana", "name": "Pacers"}},
            {"type": "team", "id": "2", "attributes": {"market": "Portland", "name": "Trail Blazers"}},
            {
                "type": "game",
                "id": "9",
                "attributes": {"start_time": "2026-12-17T19:00:00.000-05:00"},
                "relationships": {"home_team_data": link("team", "1"), "away_team_data": link("team", "2")},
            },
        ],
    }


def prizepicks(*responses):
    queue, requests, sleeps = list(responses), [], []

    def handle(request):
        requests.append(request)
        return queue.pop(0)

    app = PrizePicks("basketball_nba", transport=httpx.MockTransport(handle), sleep=sleeps.append)
    return app, requests, sleeps


def read(*lines, **options):
    return prizepicks(httpx.Response(200, json=board(*lines, **options)))[0].lines()


def test_standard_lines():
    app, requests, _ = prizepicks(httpx.Response(200, json=board(line(), line("Pts+Rebs+Asts", 39.5))))
    assert app.lines() == [
        AppLine(GAME, "Deni Avdija", "Points", Decimal("25.5"), None, None),
        AppLine(GAME, "Deni Avdija", "Pts+Rebs+Asts", Decimal("39.5"), None, None),
    ]
    assert requests[0].url.params["league_id"] == "7"


@pytest.mark.parametrize(
    "change",
    [
        {"odds_type": "goblin"},
        {"odds_type": "demon"},
        {"is_promo": True},
        {"is_live": True},
        {"in_game": True},
    ],
)
def test_other_versions_are_left_out(change):
    assert read(line(**change)) == []


def test_part_of_a_game_is_named():
    [result] = read(line(duration="12"))
    assert result.stat == "Points (1st Half)"


def test_a_board_split_into_pages_is_reported():
    with pytest.raises(ProviderError, match="no longer fits"):
        read(line(), pages=2)


@pytest.mark.parametrize("body", [{"data": []}, board() | {"data": [line() | {"relationships": {}}]}])
def test_a_changed_format_is_reported(body):
    with pytest.raises(ProviderError, match="format changed"):
        prizepicks(httpx.Response(200, json=body))[0].lines()


def test_too_many_requests_waits_before_trying_again():
    app, requests, sleeps = prizepicks(httpx.Response(429), httpx.Response(200, json=board(line())))
    assert len(app.lines()) == 1
    assert (len(requests), sleeps) == (2, [5.0])
