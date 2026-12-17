from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from slip_scanner.collector.board import AppLine
from slip_scanner.collector.http import RETRY_WAITS
from slip_scanner.collector.provider import ProviderError, ScheduledGame
from slip_scanner.collector.underdog import Underdog

GAME = ScheduledGame("7", "Denver Nuggets", "Atlanta Hawks", datetime(2026, 12, 18, 2, tzinfo=UTC))


def option(choice, multiplier="1.0", status="active"):
    return {"choice": choice, "payout_multiplier": multiplier, "status": status}


def line(options, *, stat="points", value="25.5", live=False, status="active", appearance="a1"):
    return {
        "live_event": live,
        "status": status,
        "stat_value": value,
        "options": options,
        "over_under": {"appearance_stat": {"appearance_id": appearance, "stat": stat}},
    }


def board(*lines):
    """Shaped like a real answer from 2026-12-16."""
    return {
        "players": [{"id": "p1", "first_name": "Nikola", "last_name": "Jokic"}],
        "appearances": [
            {"id": "a1", "player_id": "p1", "match_id": 7, "match_type": "Game"},
            {"id": "a2", "player_id": "p1", "match_id": 7, "match_type": "SoloGame"},
        ],
        "games": [
            {
                "id": 7,
                "full_team_names_title": "Atlanta Hawks @ Denver Nuggets",
                "scheduled_at": "2026-12-18T02:00:00Z",
            }
        ],
        "over_under_lines": list(lines),
    }


def underdog(*responses):
    queue, requests, sleeps = list(responses), [], []

    def handle(request):
        requests.append(request)
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    app = Underdog("basketball_nba", transport=httpx.MockTransport(handle), sleep=sleeps.append)
    return app, requests, sleeps


def read(*lines):
    return underdog(httpx.Response(200, json=board(*lines)))[0].lines()


def test_lines_carry_a_multiplier_for_each_side_offered():
    app, requests, _ = underdog(
        httpx.Response(
            200,
            json=board(
                line([option("lower", "0.84"), option("higher", "1.1")]),
                line([option("higher")], stat="steals", value="0.5"),
            ),
        )
    )
    assert app.lines() == [
        AppLine(GAME, "Nikola Jokic", "points", Decimal("25.5"), Decimal("1.1"), Decimal("0.84")),
        AppLine(GAME, "Nikola Jokic", "steals", Decimal("0.5"), Decimal("1.0"), None),
    ]
    assert requests[0].url.params["sport_id"] == "NBA"


def test_live_and_suspended_lines_are_left_out():
    both = [option("higher"), option("lower")]
    suspended = [option("higher", status="suspended"), option("lower", status="suspended")]
    assert read(line(both, live=True), line(both, status="suspended"), line(suspended)) == []


def test_a_suspended_side_is_not_offered():
    [result] = read(line([option("higher"), option("lower", status="suspended")]))
    assert (result.over_multiplier, result.under_multiplier) == (Decimal("1.0"), None)


def test_other_match_types_have_no_game():
    [result] = read(line([option("higher")], appearance="a2"))
    assert result.game is None


@pytest.mark.parametrize("change", [{"games": []}, {"players": None}])
def test_a_changed_format_is_reported(change):
    app, _, _ = underdog(httpx.Response(200, json=board(line([option("higher")])) | change))
    with pytest.raises(ProviderError, match="format changed"):
        app.lines()


def test_an_unknown_side_is_reported():
    with pytest.raises(ProviderError, match="format changed"):
        read(line([option("yes")]))


def test_a_page_instead_of_data_is_reported():
    app, _, _ = underdog(httpx.Response(200, text="<html>"))
    with pytest.raises(ProviderError, match="format changed"):
        app.lines()


def test_temporary_failures_are_retried():
    app, requests, sleeps = underdog(
        httpx.Response(503), httpx.ConnectError("down"), httpx.Response(200, json=board())
    )
    assert app.lines() == []
    assert (len(requests), sleeps) == (3, list(RETRY_WAITS))


@pytest.mark.parametrize(("status", "requests_made"), [(426, 1), (403, 1), (429, len(RETRY_WAITS) + 1)])
def test_refusals(status, requests_made):
    app, requests, _ = underdog(*[httpx.Response(status)] * requests_made)
    with pytest.raises(ProviderError, match=f"HTTP {status}"):
        app.lines()
    assert len(requests) == requests_made
