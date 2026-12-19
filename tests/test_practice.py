import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import count
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from slip_scanner.collector import store
from slip_scanner.collector.board import AppLine, pull_boards
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame
from slip_scanner.db.models import PracticeBet, PracticePick
from slip_scanner.matching import STATS
from slip_scanner.practice import report
from slip_scanner.practice.espn import Espn, GameResult, GameState, PlayerResult
from slip_scanner.practice.grade import grade

ET = ZoneInfo("America/New_York")
TIP = datetime(2026, 12, 17, 0, 10, tzinfo=UTC)
RATED = TIP - timedelta(hours=1)
MORNING_AFTER = TIP + timedelta(hours=8)
PRA = "player_points_rebounds_assists"


def scored(name, points, rebounds=0, assists=0, *, threes=0, steals=0, blocks=0):
    stats = {"player_points": points, "player_rebounds": rebounds, "player_assists": assists}
    more = {
        "player_threes": threes,
        "player_steals": steals,
        "player_blocks": blocks,
        "player_points_rebounds": points + rebounds,
        "player_points_assists": points + assists,
        "player_rebounds_assists": rebounds + assists,
    }
    return PlayerResult(name, True, {**stats, PRA: points + rebounds + assists, **more})


class FakeResults:
    def __init__(self, *players, state=GameState.FINAL, roster=(), games=None):
        game = GameResult("e1", "Boston Celtics", "Washington Wizards", TIP, state, ("2", "27"))
        self._games = [game] if games is None else games
        self._players, self._roster = list(players), list(roster)
        self.calls = []

    def games(self, day):
        self.calls.append(day)
        return self._games

    def players(self, game):
        self.calls.append(game.id)
        if self._players and isinstance(self._players[0], Exception):
            raise self._players[0]
        return self._players

    def rosters(self, game):
        self.calls.append("rosters")
        return [PlayerResult(name, False) for name in self._roster]


saves = count(1)


def add(engine, *bets, game="1", tip=TIP, value=0.04, flagged=False, price=-110, source_key="fanduel"):
    """Log one rating for each (player, stat, line, side)."""
    with engine.begin() as connection:
        source = store.source_id(connection, source_key)
        for player, stat, line, side in bets:
            run = store.start_run(connection, source, "manual", RATED)
            quote = PropQuote("fanduel", "FanDuel", stat, player, Decimal(line), price, price, None)
            scheduled = ScheduledGame(game, "Boston Celtics", "Washington Wizards", tip)
            [saved] = store.save_prices(
                connection,
                run=run,
                source=source,
                game=scheduled,
                quotes=[quote],
                markets=[stat],
                books=["fanduel"],
                read_at=RATED + timedelta(seconds=next(saves)),
            )
            connection.execute(
                PracticeBet.__table__.insert().values(
                    price_snapshot_id=saved.snapshot_id,
                    price_captured_at=saved.snapshot_at,
                    fair_snapshot_id=saved.snapshot_id,
                    fair_captured_at=saved.snapshot_at,
                    side=side,
                    fair_multiplicative=0.55,
                    fair_power=0.56,
                    value=value,
                    flagged=flagged,
                    minimum_value=0.03,
                )
            )


def results(engine):
    with Session(engine) as session:
        bets = session.scalars(select(PracticeBet).order_by(PracticeBet.id)).all()
    return [(bet.result, bet.actual_value and int(bet.actual_value)) for bet in bets]


def load(engine):
    with engine.connect() as connection:
        return report.load([connection], ET)


def run(engine, espn, now=MORNING_AFTER):
    return grade(engine, {"basketball_nba": espn}, timezone=ET, now=now)


def test_each_stat_side_and_outcome(clean_engine):
    add(
        clean_engine,
        ("Jayson Tatum", "player_points", "35.5", "over"),
        ("Jayson Tatum", "player_points", "35.5", "under"),
        ("Jayson Tatum", "player_rebounds", "7", "over"),
        ("Jayson Tatum", "player_assists", "6.5", "under"),
        ("Jayson Tatum", PRA, "48.5", "over"),
    )
    outcome = run(clean_engine, FakeResults(scored("Jayson Tatum", 36, 7, 6)))
    assert (outcome.games, outcome.bets, outcome.not_found, outcome.errors) == (1, 5, [], [])
    assert results(clean_engine) == [("won", 36), ("lost", 36), ("push", 7), ("won", 6), ("won", 49)]


def test_names_are_matched_by_the_same_rule(clean_engine):
    add(clean_engine, ("Derrick Jones", "player_points", "8.5", "under"))
    run(clean_engine, FakeResults(scored("Derrick Jones Jr.", 8)))
    assert results(clean_engine) == [("won", 8)]


def test_a_player_who_did_not_play_is_void(clean_engine):
    add(
        clean_engine,
        ("Payton Pritchard", "player_points", "14.5", "over"),
        ("Derrick White", "player_points", "15.5", "over"),
    )
    espn = FakeResults(PlayerResult("Payton Pritchard", False), roster=["Derrick White"])
    assert run(clean_engine, espn).not_found == []
    assert results(clean_engine) == [("void", None), ("void", None)]


def test_an_unknown_player_is_reported_and_not_tried_again(clean_engine):
    add(
        clean_engine,
        ("D. White", "player_points", "15.5", "over"),
        ("D. White", "player_points", "15.5", "under"),
    )
    espn = FakeResults(scored("Jayson Tatum", 36), roster=["Derrick White"])
    assert run(clean_engine, espn).not_found == ["D. White"]
    assert results(clean_engine) == [("not_found", None)] * 2
    assert espn.calls.count("rosters") == 1
    espn.calls.clear()
    assert (run(clean_engine, espn).bets, espn.calls) == (0, [])


def test_two_players_with_the_same_name_are_not_guessed(clean_engine):
    add(clean_engine, ("Gary Payton", "player_points", "5.5", "over"))
    run(
        clean_engine,
        FakeResults(scored("Gary Payton", 4), scored("Gary Payton II", 9)),
    )
    assert results(clean_engine) == [("not_found", None)]


def test_a_game_that_is_called_off_is_void(clean_engine):
    add(clean_engine, ("Jayson Tatum", "player_points", "27.5", "over"))
    run(clean_engine, FakeResults(state=GameState.CALLED_OFF))
    assert results(clean_engine) == [("void", None)]


@pytest.mark.parametrize("espn", [FakeResults(state=GameState.UNFINISHED), FakeResults(games=[])])
def test_a_game_without_a_final_waits(clean_engine, espn):
    add(clean_engine, ("Jayson Tatum", "player_points", "27.5", "over"))
    outcome = run(clean_engine, espn)
    assert outcome.waiting == ["Washington Wizards at Boston Celtics, Dec 16"]
    assert results(clean_engine) == [("pending", None)]


def test_games_that_have_not_started_are_not_looked_up(clean_engine):
    add(clean_engine, ("Jayson Tatum", "player_points", "27.5", "over"))
    espn = FakeResults()
    assert (run(clean_engine, espn, now=TIP).bets, espn.calls) == (0, [])


def test_one_game_failing_does_not_stop_the_others(clean_engine):
    add(clean_engine, ("Jayson Tatum", "player_points", "27.5", "over"))
    add(
        clean_engine, ("Jayson Tatum", "player_points", "27.5", "over"), game="0", tip=TIP - timedelta(days=1)
    )

    class Flaky(FakeResults):
        def games(self, day):
            if day == date(2026, 12, 15):
                raise ProviderError("HTTP 502")
            return super().games(day)

    outcome = run(clean_engine, Flaky(scored("Jayson Tatum", 36)))
    assert outcome.errors == ["Washington Wizards at Boston Celtics, Dec 15: HTTP 502"]
    assert sorted(results(clean_engine), key=str) == [("pending", None), ("won", 36)]


@pytest.mark.parametrize(
    "change",
    [
        {"result": "won"},
        {"graded_at": RATED},
        {"result": "won", "graded_at": RATED},
        {"result": "void", "graded_at": RATED, "actual_value": 3},
        {"result": "maybe", "graded_at": RATED},
    ],
)
def test_half_graded_rows_are_rejected(clean_engine, change):
    add(clean_engine, ("Jayson Tatum", "player_points", "27.5", "over"))
    with pytest.raises(IntegrityError), clean_engine.begin() as connection:
        connection.execute(PracticeBet.__table__.update().values(**change))


def test_the_report_counts_each_bet_once(clean_engine):
    tatum = ("Jayson Tatum", "player_points", "27.5", "over")
    add(clean_engine, tatum, value=0.06, flagged=True, price=110)
    add(clean_engine, tatum, value=-0.02, price=-125)
    add(clean_engine, ("Payton Pritchard", "player_points", "14.5", "over"), value=0.04, flagged=True)
    add(clean_engine, ("Sam Hauser", "player_points", "9.5", "under"), value=0.015)
    players = [
        scored("Jayson Tatum", 36),
        scored("Sam Hauser", 13),
        PlayerResult("Payton Pritchard", False),
    ]
    run(clean_engine, FakeResults(*players))
    ratings = load(clean_engine)
    last = report.graded_bets(ratings, flagged=False)
    first_flagged = report.graded_bets(ratings, flagged=True)
    text = "\n".join(report.describe(ratings))
    assert sorted((bet.value, bet.profit) for bet in last) == [(-0.02, 0.8), (0.015, -1.0)]
    assert [(bet.value, bet.profit) for bet in first_flagged] == [(0.06, pytest.approx(1.1))]
    assert "Ratings: 1 lost, 1 void, 2 won" in text
    assert "only one game" in text


def test_a_bet_read_through_two_sources_counts_once(clean_engine):
    """FanDuel's own site and The Odds API each store their own game and player."""
    bet = ("player_points", "8.5", "under")
    add(clean_engine, ("Derrick Jones Jr.", *bet), value=0.01)
    later = TIP + timedelta(minutes=10)
    add(clean_engine, ("Derrick Jones", *bet), value=0.02, game="abc", tip=later, source_key="the_odds_api")
    run(clean_engine, FakeResults(scored("Derrick Jones Jr.", 8)))
    assert results(clean_engine) == [("won", 8)] * 2
    assert [bet.value for bet in report.graded_bets(load(clean_engine), flagged=False)] == [0.02]


def add_pick(
    engine, player, line, side, *, stat="points", app="underdog", chance=0.55, needs=0.5345, game="u1"
):
    """Log one app pick, with Pinnacle's price for the same line as its fair price."""
    market = STATS["basketball_nba"][stat]
    read_at = RATED + timedelta(seconds=next(saves))

    class App:
        key, sport = app, "basketball_nba"

        def lines(self):
            scheduled = ScheduledGame(game, "BOS Celtics", "WAS Wizards", TIP)
            return [AppLine(scheduled, player, stat, Decimal(line), None, None)]

    [board] = pull_boards(engine, [App()], clock=lambda: read_at)
    with engine.begin() as connection:
        source = store.source_id(connection, "pinnacle")
        [fair] = store.save_prices(
            connection,
            run=store.start_run(connection, source, "manual", read_at),
            source=source,
            game=ScheduledGame("p1", "Boston Celtics", "Washington Wizards", TIP),
            quotes=[
                PropQuote("pinnacle", "Pinnacle", market, "Pinnacle's name", Decimal(line), -110, -110, None)
            ],
            markets=[market],
            books=["pinnacle"],
            read_at=read_at,
        )
        connection.execute(
            PracticePick.__table__.insert().values(
                board_line_id=next(iter(board.row_ids.values())),
                fair_snapshot_id=fair.snapshot_id,
                fair_captured_at=fair.snapshot_at,
                side=side,
                fair_multiplicative=chance,
                fair_power=chance + 0.01,
                needs=needs,
            )
        )


def load_picks(engine):
    with engine.connect() as connection:
        return report.load_picks([connection], ET)


def test_app_picks_are_graded_like_bets_and_by_the_apps_own_name_for_the_player(clean_engine):
    add(clean_engine, ("Jayson Tatum", "player_points", "35.5", "over"))
    with clean_engine.begin() as connection:  # A bet and a pick can have the same id.
        same = connection.scalar(select(PracticeBet.id))
        connection.execute(text(f"ALTER TABLE practice_pick ALTER COLUMN id RESTART WITH {same}"))
    add_pick(clean_engine, "Jayson Tatum", "35.5", "under")
    add_pick(clean_engine, "Derrick Jones", "48", "over", stat="pts_rebs_asts", app="sleeper")
    add_pick(clean_engine, "Payton Pritchard", "14.5", "over")
    add_pick(clean_engine, "D. White", "15.5", "over")
    espn = FakeResults(
        scored("Jayson Tatum", 36),
        scored("Derrick Jones Jr.", 30, 10, 8),
        PlayerResult("Payton Pritchard", False),
    )
    outcome = run(clean_engine, espn)
    assert (outcome.games, outcome.bets, outcome.picks, outcome.not_found) == (1, 1, 4, ["D. White"])
    with Session(clean_engine) as session:
        picks = session.scalars(select(PracticePick).order_by(PracticePick.id)).all()
    assert [(pick.result, pick.actual_value and int(pick.actual_value)) for pick in picks] == [
        ("lost", 36),
        ("push", 48),
        ("void", None),
        ("not_found", None),
    ]
    assert results(clean_engine) == [("won", 36)]
    assert (run(clean_engine, espn).picks, espn.calls.count("e1")) == (0, 1)


def test_the_report_counts_each_app_pick_once_at_its_last_side(clean_engine):
    add_pick(clean_engine, "Jayson Tatum", "35.5", "under", chance=0.51)
    add_pick(clean_engine, "Jayson Tatum", "35.5", "over", chance=0.56)
    add_pick(clean_engine, "Sam Hauser", "9.5", "under", chance=0.50)
    add_pick(
        clean_engine, "Sam Hauser", "9.5", "under", app="prizepicks", stat="Points", chance=0.50, needs=None
    )
    run(clean_engine, FakeResults(scored("Jayson Tatum", 36), scored("Sam Hauser", 13)))
    text = "\n".join(report.describe([], load_picks(clean_engine), unchecked={"underdog", "sleeper"}))
    assert "App picks: 3 lost, 1 won" in text
    once, early_late = text.split("Early against late")
    assert [line.split()[:7] for line in once.splitlines() if "only one game" in line] == [
        ["prizepicks", "1", "1", "50.0%", "0.0%", "-", "only"],
        ["underdog", "2", "1", "53.0%", "50.0%", "53.4%", "only"],
        ["+3%", "or", "more", "1", "1", "56.0%", "100.0%"],
    ]
    # All of them were rated in the same stretch before the game, every app together.
    assert [line.split("  only")[0].split() for line in early_late.splitlines() if "only one game" in line][
        0
    ][-5:] == ["3", "1", "52.0%", "33.3%", "53.4%"]
    assert text.endswith('so "needed" may be wrong: underdog')


def test_the_range_of_luck_for_app_picks_counts_games(clean_engine):
    picks = [
        report.Pick(id_, (id_,), "basketball_nba", "sleeper", game, 0.5, 0.5, result)
        for id_, (game, result) in enumerate([(1, "won"), (1, "won"), (2, "lost"), (2, "lost"), (2, "push")])
    ]
    [row] = [line for line in report.describe([], picks) if "sleeper" in line]
    # Two games, each 1 pick away from the average of 50%.
    assert row.split() == ["sleeper", "4", "2", "50.0%", "50.0%", "50.0%", f"+/-{1.96 * 2**0.5 / 4:.1%}"]


def test_summary():
    bets = [
        report.Rating(0, (), "basketball_nba", game, value, odds, False, result)
        for game, value, odds, result in [
            (1, 0.05, 100, "won"),
            (1, 0.05, 100, "won"),
            (2, 0.02, 100, "lost"),
            (2, 0.00, -110, "push"),
        ]
    ]
    summary = report.summarize(bets)
    assert (summary.bets, summary.games) == (4, 2)
    assert (summary.promised, summary.actual) == (pytest.approx(0.03), 0.25)
    # Each game is 1.5 units from its share of the average.
    assert summary.luck == pytest.approx(1.96 * (1.5**2 * 2) ** 0.5 / 4)


def test_an_empty_log(clean_engine):
    assert list(report.describe(load(clean_engine))) == ["Ratings: none"]


def event(name="STATUS_FINAL", completed=True):
    teams = [("home", "Boston Celtics", "2"), ("away", "Washington Wizards", "27")]
    return {
        "id": "401910117",
        "date": "2026-12-17T00:10Z",
        "status": {"type": {"name": name, "completed": completed}},
        "competitions": [
            {"competitors": [{"homeAway": side, "team": {"displayName": n, "id": i}} for side, n, i in teams]}
        ],
    }


def athlete(name, *stats):
    return {"athlete": {"displayName": name}, "didNotPlay": not stats, "stats": list(stats)}


def espn(*bodies, sport="basketball_nba"):
    queue, requests = list(bodies), []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=queue.pop(0))

    return Espn(sport, transport=httpx.MockTransport(handle), sleep=lambda _: None), requests


@pytest.mark.parametrize(
    ("name", "completed", "state"),
    [
        ("STATUS_FINAL", True, GameState.FINAL),
        ("STATUS_IN_PROGRESS", False, GameState.UNFINISHED),
        ("STATUS_POSTPONED", True, GameState.CALLED_OFF),
        ("STATUS_CANCELED", False, GameState.CALLED_OFF),
    ],
)
def test_espn_games(name, completed, state):
    site, requests = espn({"events": [event(name, completed)]})
    assert site.games(date(2026, 12, 16)) == [
        GameResult("401910117", "Boston Celtics", "Washington Wizards", TIP, state, ("2", "27"))
    ]
    assert requests[0].url.params["dates"] == "20261216"


def box(*teams):
    names = ["MIN", "PTS", "REB", "AST", "3PT", "STL", "BLK"]
    return {
        "boxscore": {
            "players": [{"statistics": [{"names": names, "athletes": list(team)}]} for team in teams]
        }
    }


def test_espn_box_score_and_rosters():
    sheet = box([athlete("Anthony Davis", "38", "31", "19", "3", "1-8", "2", "4")], [athlete("Paul George")])
    rosters = [{"athletes": [{"id": "1", "displayName": name}]} for name in ("Derrick White", "Trae Young")]
    site, requests = espn(sheet, *rosters)
    game = GameResult("1", "Boston Celtics", "Washington Wizards", TIP, GameState.FINAL, ("2", "27"))
    assert site.players(game) == [
        scored("Anthony Davis", 31, 19, 3, threes=1, steals=2, blocks=4),
        PlayerResult("Paul George", False),
    ]
    assert site.rosters(game) == [PlayerResult("Derrick White", False), PlayerResult("Trae Young", False)]
    assert [request.url.path.split("/")[-2:] for request in requests[1:]] == [
        ["2", "roster"],
        ["27", "roster"],
    ]


@pytest.mark.parametrize(
    "body",
    [
        box([athlete("Anthony Davis", "38", "31", "19", "3", "1-8", "2", "4")]),
        box([athlete("Anthony Davis", "38", "31")], []),
        box([athlete("Anthony Davis", "38", "--", "19", "3", "1-8", "2", "4")], []),
        box([athlete("Anthony Davis", "38", "31", "19", "3", "1", "2", "4")], []),
        box([athlete("Anthony Davis", "38", "31", "19", "3", "1-8", "2", "--")], []),
        {"boxscore": {}},
    ],
)
def test_an_incomplete_box_score_is_reported(body):
    """Otherwise a missing team would turn its players' bets into voids."""
    game = GameResult("1", "Boston Celtics", "Washington Wizards", TIP, GameState.FINAL, ("2", "27"))
    with pytest.raises(ProviderError, match="ESPN's format changed"):
        espn(body)[0].players(game)


def test_the_report_compares_picks_rated_early_with_picks_rated_late():
    def pick(id_, minutes, result, *, line="a", book="pinnacle"):
        return report.Pick(id_, (line,), "basketball_nba", "underdog", 1, 0.56, 0.53, result, book, minutes)

    picks = [
        pick(1, 600, "lost"),  # Rated 10 hours before the game.
        pick(2, 400, "won"),  # The same line again in the same stretch: the last one counts.
        pick(3, 45, "lost"),  # And again in the last hour.
        pick(4, 75, "won", line="b"),
        pick(5, 30, "won", book="fanduel"),
        pick(6, None, "won", line="c"),  # Not known when: in no stretch.
    ]
    text = "\n".join(report.describe([], picks)).split("Early against late")[1]
    names = [re.split(r"\s{2,}", line.strip())[0] for line in text.splitlines()[2:]]
    assert names == [
        "By Pinnacle's fair price:",
        "under 1 hour",
        "+3% or more",
        "1 hour to 90 min",
        "+3% or more",
        "over 3 hours",
        "+3% or more",
        "By FanDuel's fair price:",
        "under 1 hour",
        "+3% or more",
    ]
    assert "under 1 hour      1      1     56.0%     0.0%" in text
    assert "over 3 hours      1      1     56.0%   100.0%" in text
    assert [
        report.Pick(1, (), "x", "a", 1, 0.5, None, "won", "pinnacle", m).taken for m in (59, 60, 89, 90, 180)
    ] == [
        "under 1 hour",
        "1 hour to 90 min",
        "1 hour to 90 min",
        "1.5 to 3 hours",
        "over 3 hours",
    ]
