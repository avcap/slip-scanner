from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from slip_scanner.collector.board import AppLine
from slip_scanner.collector.provider import ProviderError, ScheduledGame
from slip_scanner.collector.sleeper import TEAMS, Sleeper
from slip_scanner.matching import team_key

GAME = ScheduledGame("77", "Indiana Pacers", "Portland Trail Blazers", datetime(2026, 12, 18, tzinfo=UTC))


def option(side, pays, *, line=26.5, status="active"):
    return {"status": status, "outcome": side, "outcome_value": line, "payout_multiplier": pays}


def item(*options, stat="points", player="1", **changes):
    details = {
        "status": "active",
        "sport": "nba",
        "subject_type": "player",
        "outcome_type": "over_under",
        "game_status": "pre_game",
        "game_id": "77",
        "subject_id": player,
        "wager_type": stat,
        "options": list(options) or [option("over", "1.78"), option("under", "1.83")],
    }
    return {**details, **changes}


# Shaped like real answers from 2026-12-17.
GAMES = [
    {
        "game_id": "77",
        "sport": "nba",
        "start_time": 1797552000000,
        "metadata": {"home_team": {"team": "IND"}, "away_team": {"team": "POR"}},
    },
    {"game_id": "78", "sport": "cs", "metadata": {}},
]
PLAYERS = {
    "1": {"player_id": "1", "first_name": "Deni", "last_name": "Avdija"},
    "2": {"player_id": "2", "first_name": "Nenê", "last_name": ""},
}


def sleeper(*boards, games=GAMES, players=PLAYERS):
    queue, paths = list(boards), []

    def handle(request):
        paths.append(request.url.path)
        if request.url.path == "/lines/available":
            return httpx.Response(200, json=queue.pop(0))
        return httpx.Response(200, json=games if "game_picker" in request.url.path else players)

    return Sleeper("basketball_nba", transport=httpx.MockTransport(handle), sleep=lambda _: None), paths


def read(*items, **answers):
    return sleeper(list(items), **answers)[0].lines()


def test_lines_with_the_payout_of_each_side():
    assert read(item(), item(stat="pts_reb_ast", player="2")) == [
        AppLine(GAME, "Deni Avdija", "points", Decimal("26.5"), Decimal("1.78"), Decimal("1.83")),
        AppLine(GAME, "Nenê", "pts_reb_ast", Decimal("26.5"), Decimal("1.78"), Decimal("1.83")),
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"sport": "nfl", "game_id": "unknown"},
        {"status": "suspended"},
        {"game_status": "in_game"},
        {"subject_type": "team", "subject_id": "IND"},
        {"outcome_type": "yes_no"},
    ],
)
def test_other_offers_are_left_out(change):
    assert read(item(**change)) == []


def test_one_side_and_different_numbers():
    assert read(item(option("over", "1.9"), option("under", "1.7", status="suspended"))) == [
        AppLine(GAME, "Deni Avdija", "points", Decimal("26.5"), Decimal("1.9"), None)
    ]
    assert read(item(option("over", "1.9"), option("under", "1.7", line=27))) == [
        AppLine(GAME, "Deni Avdija", "points", Decimal("26.5"), Decimal("1.9"), None),
        AppLine(GAME, "Deni Avdija", "points", Decimal("27"), None, Decimal("1.7")),
    ]


def test_names_are_read_again_only_for_a_new_player():
    app, paths = sleeper([item()], [item()], [item(player="2")], players=PLAYERS)
    for _ in range(3):
        app.lines()
    assert paths.count("/players/nba") == 1

    app, paths = sleeper([item()], [item(player="3")], players=dict(PLAYERS))
    app.lines()
    with pytest.raises(ProviderError, match="Sleeper's format changed: KeyError '3'"):
        app.lines()
    assert paths.count("/players/nba") == 2


@pytest.mark.parametrize(
    "broken",
    [
        {"games": []},
        {"games": [{**GAMES[0], "metadata": {"home_team": {"team": "SEA"}, "away_team": {"team": "POR"}}}]},
        {"players": {}},
        {"players": []},
    ],
)
def test_a_changed_format_is_reported(broken):
    with pytest.raises(ProviderError, match="Sleeper's format changed"):
        read(item(), **broken)


def test_every_team_is_known_once():
    assert len({team_key(name) for name in TEAMS["nba"].values()}) == 30
