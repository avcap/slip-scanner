"""What is different in the NFL: stats, the sites' answers, week-long boards, credits and grading."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from slip_scanner.collector import store
from slip_scanner.collector.board import AppLine, pull_boards
from slip_scanner.collector.collect import EVERY_GAME, ONE_DAY, OddsSource, collect_now
from slip_scanner.collector.config import CollectorConfig
from slip_scanner.collector.fanduel import MARKETS, FanDuel
from slip_scanner.collector.pinnacle import UNITS, Pinnacle
from slip_scanner.collector.prizepicks import PrizePicks
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage
from slip_scanner.collector.sleeper import TEAMS, Sleeper
from slip_scanner.collector.underdog import Underdog
from slip_scanner.comparison.compare import Game
from slip_scanner.comparison.run import compare_run
from slip_scanner.comparison.text import STAT_NAMES, describe
from slip_scanner.db.models import BoardLine, PracticeBet
from slip_scanner.matching import STATS, team_key
from slip_scanner.payouts import load_payouts
from slip_scanner.practice import report
from slip_scanner.practice.espn import Espn, GameResult, GameState
from slip_scanner.practice.grade import grade
from slip_scanner.watch import Watcher

NFL = "americanfootball_nfl"
ET = ZoneInfo("America/New_York")
CONFIG_FOLDER = Path(__file__).parents[1] / "config"
CONFIG = CollectorConfig.load(CONFIG_FOLDER / "nfl.yaml")
PAYOUTS = load_payouts(CONFIG_FOLDER / "payouts.yaml")
KICKOFF = datetime(2026, 12, 18, 1, 15, tzinfo=UTC)
NOON = KICKOFF - timedelta(hours=8)
TEAMS_TONIGHT = ("Los Angeles Chargers", "San Francisco 49ers")
TONIGHT = ScheduledGame("1", *TEAMS_TONIGHT, KICKOFF)
SATURDAY = ScheduledGame("2", "Buffalo Bills", "Chicago Bears", KICKOFF + timedelta(days=2))
MONDAY = ScheduledGame("3", "Kansas City Chiefs", "New England Patriots", KICKOFF + timedelta(days=4))


def site(*bodies):
    queue, requests = list(bodies), []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=queue.pop(0))

    return {"transport": httpx.MockTransport(handle), "sleep": lambda _: None}, requests


# Stats, teams and settings


def test_every_stat_can_be_compared_printed_and_graded():
    markets = set(STATS[NFL].values())
    assert markets == set(CONFIG.sources["pinnacle"].markets) == set(CONFIG.sources["the_odds_api"].markets)
    assert markets <= STAT_NAMES.keys() & UNITS.keys()
    assert set(CONFIG.sources["fanduel"].markets) <= markets & MARKETS.keys()
    assert CONFIG.sources["the_odds_api"].books == ("draftkings",)


def test_an_assist_is_not_the_same_thing_in_both_sports():
    assert STATS["basketball_nba"]["assists"] == "player_assists"
    assert "assists" not in STATS[NFL]
    assert not set(STATS["basketball_nba"].values()) & set(STATS[NFL].values())


def test_no_two_teams_of_either_sport_share_a_key():
    names = [name for teams in TEAMS.values() for name in teams.values()]
    assert len({team_key(name) for name in names}) == len(names) == 62


# The sites' answers, shaped like the real ones of 2026-12-17


def test_pinnacle():
    def prop(id_, player, units, category="Player Props"):
        return {
            "id": id_,
            "type": "special",
            "isLive": False,
            "units": units,
            "special": {"category": category, "description": f"{player} Total {units}"},
            "participants": [{"id": id_ * 10, "name": "Over"}, {"id": id_ * 10 + 1, "name": "Under"}],
        }

    def price(id_, line, over, under):
        sides = [(id_ * 10, over), (id_ * 10 + 1, under)]
        prices = [{"participantId": side, "points": line, "price": odds} for side, odds in sides]
        return {"matchupId": id_, "type": "total", "period": 0, "prices": prices}

    props = [prop(2, "Brock Purdy", "Touchdown Passes"), prop(3, "Mike Evans", "Touchdowns")]
    options, requests = site([], props, [price(2, 2.5, 137, -167), price(3, 0.5, 135, -164)])
    api = Pinnacle(NFL, **options)
    api.games(NOON, KICKOFF)
    [quote] = api.props("1", CONFIG.sources["pinnacle"].markets, ["pinnacle"])
    assert (quote.market, quote.player, quote.line) == ("player_pass_tds", "Brock Purdy", Decimal("2.5"))
    assert (quote.over_price, quote.under_price) == (137, -167)
    assert requests[0].url.path == "/0.1/leagues/889/matchups"


def test_fanduel_reads_each_tab_once_and_skips_alternate_lines():
    def market(kind, player, line, over, under):
        sides = [("Over", over), ("Under", under)]
        runners = [
            {
                "runnerName": f"{player} {side}",
                "handicap": line,
                "result": {"type": side.upper()},
                "runnerStatus": "ACTIVE",
                "winRunnerOdds": {"americanDisplayOdds": {"americanOddsInt": odds}},
            }
            for side, odds in sides
        ]
        return {"marketType": kind, "marketStatus": "OPEN", "inPlay": False, "runners": runners}

    def page(*markets):
        return {"attachments": {"markets": dict(enumerate(markets))}}

    options, requests = site(
        page(
            market("PLAYER_X_PASSING_YARDS_HIGH", "Brock Purdy", 264.5, -113, -113),
            market("PLAYER_X_PASSING_TOUCHDOWNS_HIGH", "Brock Purdy", 2.5, 126, -165),
            market("PLAYER_X_ALT_PASSING_YARDS_HIGH", "Brock Purdy", 0, -600, 500),
        ),
        page(market("PLAYER_X_RUSHING_YARDS_LOW", "Keaton Mitchell", 5.5, -106, -120)),
        page(
            market("PLAYER_X_RECEPTIONS_MEDIUM", "Deebo Samuel", 3.5, -108, -122),
            market("PLAYER_X_RECEIVING_YARDS_MEDIUM", "Keenan Allen", 35.5, -113, -113),
            market("PLAYER_X_RUSHING_+_RECEIVING_YARDS", "Deebo Samuel", 51.5, -113, -113),
        ),
    )
    quotes = FanDuel(NFL, **options).props("1", CONFIG.sources["fanduel"].markets, ["fanduel"])
    assert [(quote.market, quote.player, quote.line, quote.over_price) for quote in quotes] == [
        ("player_pass_yds", "Brock Purdy", Decimal("264.5"), -113),
        ("player_pass_tds", "Brock Purdy", Decimal("2.5"), 126),
        ("player_rush_yds", "Keaton Mitchell", Decimal("5.5"), -106),
        ("player_receptions", "Deebo Samuel", Decimal("3.5"), -108),
        ("player_reception_yds", "Keenan Allen", Decimal("35.5"), -113),
    ]
    assert [request.url.params["tab"] for request in requests] == [
        "passing-props",
        "rushing-props",
        "receiving-props",
    ]


def test_sleeper_has_only_a_code_for_each_team():
    line = {
        "status": "active",
        "sport": "nfl",
        "subject_type": "player",
        "outcome_type": "over_under",
        "game_status": "pre_game",
        "game_id": "1",
        "subject_id": "9",
        "wager_type": "field_goal_made",
        "options": [
            {"status": "active", "outcome": side, "outcome_value": 1.5, "payout_multiplier": pays}
            for side, pays in (("over", "1.61"), ("under", "1.99"))
        ],
    }
    details = {"home_team": "LAC", "away_team": "SF"}
    game = {"game_id": "1", "sport": "nfl", "start_time": 1797556500000, "metadata": details}
    players = {"9": {"player_id": "9", "first_name": "Eddy", "last_name": "Pineiro"}}
    options, requests = site([line, {**line, "sport": "nba"}], [game], players)
    assert Sleeper(NFL, **options).lines() == [
        AppLine(TONIGHT, "Eddy Pineiro", "field_goal_made", Decimal("1.5"), Decimal("1.61"), Decimal("1.99"))
    ]
    assert requests[-1].url.path == "/players/nfl"


@pytest.mark.parametrize(
    ("app", "parameter", "value", "empty"),
    [
        (
            Underdog,
            "sport_id",
            "NFL",
            {"players": [], "appearances": [], "games": [], "over_under_lines": []},
        ),
        (PrizePicks, "league_id", "9", {"meta": {"total_pages": 1}, "included": [], "data": []}),
    ],
)
def test_the_other_apps_are_asked_for_the_nfl(app, parameter, value, empty):
    options, requests = site(empty)
    assert app(NFL, **options).lines() == []
    assert requests[0].url.params[parameter] == value


# Comparing

PLAYERS = {"1": "Kaelon Black", "2": "D'Andre Swift", "3": "TreVeyon Henderson"}


class Book:
    def __init__(self, key, book, *reads, cost=0):
        self.key, self.book, self.reads, self.cost = key, book, list(reads), cost
        self.asked, self.usage = [], Usage(65, 435) if cost else None
        self.sport, self.schedule, self.games_asked = NFL, [TONIGHT], []

    def games(self, start, end):
        return [game for game in self.schedule if start <= game.starts_at <= end]

    def props_cost(self, markets, books):
        return self.cost * len(markets)

    def props(self, game_id, markets, books):
        self.asked.append(markets)
        self.games_asked.append(game_id)
        over, under = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        player = PLAYERS[game_id]
        quote = PropQuote(self.book, self.book, "player_rush_yds", player, Decimal("29.5"), over, under, None)
        return [quote]


class App:
    key, sport = "underdog", NFL

    def __init__(self, *lines):
        self.boards = [list(lines)]

    def lines(self):
        return self.boards.pop(0) if len(self.boards) > 1 else self.boards[0]


def app_line(game=TONIGHT, stat="rushing_yds", line="29.5"):
    return AppLine(game, PLAYERS[game.external_id], stat, Decimal(line), Decimal(1), Decimal(1))


FAIR, GOOD = (114, -144), (-113, -113)  # The under is worth +5.2%.


def compare_tonight(engine, *, app=None, spend_credits, games=(TONIGHT,), until=None):
    pinnacle, paid = Book("pinnacle", "pinnacle", FAIR), Book("the_odds_api", "draftkings", GOOD, cost=1)
    pinnacle.schedule = paid.schedule = list(games)
    seconds = count()

    def clock():
        return NOON + timedelta(seconds=next(seconds))

    sources = [OddsSource(book, CONFIG.sources[book.key]) for book in (pinnacle, paid)]
    boards = pull_boards(engine, [app or App()], clock=clock)
    window = ONE_DAY if until else EVERY_GAME
    results = [collect_now(engine, source, window=window, clock=clock) for source in sources]
    found = compare_run(
        engine,
        sources,
        CONFIG,
        PAYOUTS,
        results,
        boards,
        spend_credits=spend_credits,
        until=until,
        clock=clock,
    )
    return found, paid


def test_draftkings_is_read_again_only_for_the_stat_and_only_when_allowed(clean_engine):
    found, paid = compare_tonight(clean_engine, spend_credits=True)
    assert [(bet.key.seller, bet.side) for bet in found.flagged] == [("draftkings", "under")]
    assert "DraftKings: Kaelon Black UNDER 29.5 rushing yards at -113, edge +5.2%" in "\n".join(
        describe(found, CONFIG, PAYOUTS)
    )
    assert [len(markets) for markets in paid.asked] == [10, 1]


def test_draftkings_is_not_flagged_when_the_second_look_may_not_cost_anything(clean_engine):
    found, paid = compare_tonight(clean_engine, spend_credits=False)
    assert (found.flagged, found.errors) == ([], ["draftkings cannot be read again for free"])
    assert len(paid.asked) == 1


def test_every_game_of_the_week_is_compared(clean_engine):
    app = App(app_line(), app_line(SATURDAY), app_line(MONDAY), app_line(stat="assists"))
    found, paid = compare_tonight(clean_engine, app=app, spend_credits=True, games=[TONIGHT, SATURDAY])
    assert [chance.line.game for chance in found.comparison.app_chances] == [
        Game(game.home_team, game.away_team, game.starts_at) for game in (TONIGHT, SATURDAY)
    ]
    assert paid.games_asked == ["1", "1"]  # DraftKings costs credits, so only tonight's game, on both looks.
    text = "\n".join(describe(found, CONFIG, PAYOUTS))
    best = text.split("BEST PICK IN EACH GAME, WORTH IT OR NOT: 2 games\n")[1].splitlines()[:2]
    assert best[0].startswith(
        "  DraftKings: +5.2%   55.8%   53.1%  Kaelon Black UNDER 29.5 rushing yards at -113"
    )
    assert best[1].startswith("  Underdog: +4.4%   55.8%   53.5%  D'Andre Swift UNDER 29.5 rushing yards")
    assert best[1].endswith("(Bears at Bills, Sat 8:15 PM) [payouts not checked by you]")
    assert (
        "NO PINNACLE PRICES IN THIS READ: 1 games\n  New England Patriots at Kansas City Chiefs, Mon 8:15 PM"
        in text
    )


def test_one_day_only(clean_engine):
    """For a last look before a kickoff. The board is still saved whole."""
    found, _ = compare_tonight(
        clean_engine,
        app=App(app_line(), app_line(SATURDAY)),
        spend_credits=False,
        games=[TONIGHT, SATURDAY],
        until=NOON + ONE_DAY,
    )
    assert [chance.line.player for chance in found.comparison.app_chances] == ["Kaelon Black"]
    assert found.comparison.games_without_fair_price == []
    with Session(clean_engine) as session:
        assert session.scalar(select(func.count()).select_from(BoardLine)) == 2


def test_the_watch_covers_the_whole_week(clean_engine):
    app = App()
    app.boards = [
        [app_line(), app_line(SATURDAY)],
        [app_line(line="30.5"), app_line(SATURDAY, line="31.5")],
    ]
    now = [NOON]

    def wait(seconds):
        now[0] += timedelta(seconds=seconds)

    said = []
    pinnacle = OddsSource(Book("pinnacle", "pinnacle", (-110, -110)), CONFIG.sources["pinnacle"])
    watcher = Watcher(
        clean_engine, [pinnacle], [app], CONFIG, PAYOUTS, say=said.append, clock=lambda: now[0], sleep=wait
    )
    watcher.run(NOON + timedelta(seconds=50))
    assert sorted(message.split("  ", 1)[1] for message in said) == [
        "MOVED     Underdog: D'Andre Swift rushing yards 29.5 -> 31.5 (no Pinnacle price)",
        "MOVED     Underdog: Kaelon Black rushing yards 29.5 -> 30.5 (Pinnacle has 29.5)",
    ]


# Grading


def table(name, keys, *rows):
    return {
        "name": name,
        "keys": keys,
        "athletes": [
            {"athlete": {"id": id_, "displayName": player}, "stats": list(stats)}
            for id_, player, *stats in rows
        ],
    }


PASSING = ["completions/passingAttempts", "passingYards", "passingTouchdowns", "interceptions"]
TABLES = [
    table("passing", PASSING, ("1", "Brock Purdy", "21/30", "255", "3", "1")),
    table("rushing", ["rushingAttempts", "rushingYards"], ("1", "Brock Purdy", "3", "-2")),
    table("receiving", ["receptions", "receivingYards"], ("2", "Deebo Samuel Sr.", "4", "51")),
    table("kicking", ["fieldGoalsMade/fieldGoalAttempts"], ("3", "Eddy Piñeiro", "2/3")),
    table("interceptions", ["interceptions"], ("4", "Fred Warner", "1")),
]
EMPTY = [{**item, "athletes": []} for item in TABLES]
RESULT = GameResult("77", *TEAMS_TONIGHT, KICKOFF, GameState.FINAL, ("24", "25"))


def box(*teams):
    return {"boxscore": {"players": [{"statistics": tables} for tables in teams]}}


def roster(*players):
    return {"athletes": [{"position": "offense", "items": [{"id": i, "displayName": n} for i, n in players]}]}


def dressed(*players):
    return {"entries": [{"playerId": i, "valid": valid, "didNotPlay": out} for i, valid, out in players]}


def test_the_box_score_has_every_stat_and_a_zero_for_the_rest():
    options, _ = site(box(TABLES, EMPTY))
    players = {player.name: player.stats for player in Espn(NFL, **options).players(RESULT)}
    assert players["Brock Purdy"] == {
        "player_pass_yds": 255,
        "player_pass_completions": 21,
        "player_pass_attempts": 30,
        "player_pass_tds": 3,
        "player_pass_interceptions": 1,
        "player_rush_yds": -2,
        "player_rush_attempts": 3,
        "player_receptions": 0,
        "player_reception_yds": 0,
        "player_field_goals": 0,
    }
    assert (
        players["Eddy Piñeiro"]["player_field_goals"],
        players["Deebo Samuel Sr."]["player_receptions"],
    ) == (
        2,
        4,
    )
    # An interception caught is not one thrown.
    assert players["Fred Warner"]["player_pass_interceptions"] == 0


@pytest.mark.parametrize(
    "body",
    [
        box(TABLES),
        box(TABLES, EMPTY[1:]),
        box([table("passing", PASSING, ("1", "Brock Purdy", "21", "255", "3", "1")), *EMPTY[1:]], EMPTY),
    ],
)
def test_an_incomplete_box_score_is_reported(body):
    options, _ = site(body)
    with pytest.raises(ProviderError, match="ESPN's format changed"):
        Espn(NFL, **options).players(RESULT)


def test_bets_are_graded_from_the_box_score_or_the_list_of_who_played(clean_engine):
    bets = [
        ("Brock Purdy", "player_pass_tds", "2.5", "over"),
        ("Deebo Samuel", "player_reception_yds", "51.5", "over"),
        ("Deebo Samuel", "player_rush_yds", "7.5", "under"),
        ("Kyle Juszczyk", "player_receptions", "0.5", "under"),  # Played without a catch.
        ("George Kittle", "player_receptions", "4.5", "under"),  # Did not dress.
        ("Ricky Pearsall", "player_receptions", "3.5", "under"),  # Not in the game's list at all.
        ("Kyle Williams", "player_receptions", "3.5", "under"),  # On neither team.
    ]
    numbers = count(1)
    with clean_engine.begin() as connection:
        source = store.source_id(connection, "the_odds_api")
        for player, stat, line, side in bets:
            quote = PropQuote("draftkings", "DraftKings", stat, player, Decimal(line), -110, -110, None)
            [saved] = store.save_prices(
                connection,
                run=store.start_run(connection, source, "manual", NOON),
                source=source,
                game=TONIGHT,
                quotes=[quote],
                markets=[stat],
                books=["draftkings"],
                read_at=NOON + timedelta(minutes=next(numbers)),
            )
            connection.execute(
                PracticeBet.__table__.insert().values(
                    price_snapshot_id=saved.snapshot_id,
                    price_captured_at=saved.snapshot_at,
                    fair_snapshot_id=saved.snapshot_id,
                    fair_captured_at=saved.snapshot_at,
                    side=side,
                    fair_multiplicative=0.5,
                    fair_power=0.5,
                    value=0.04,
                    flagged=False,
                    minimum_value=0.03,
                )
            )
    event = {
        "id": "77",
        "date": "2026-12-18T01:15Z",
        "status": {"type": {"name": "STATUS_FINAL", "completed": True}},
        "competitions": [
            {
                "competitors": [
                    {"homeAway": side, "team": {"displayName": name, "id": id_}}
                    for side, name, id_ in zip(("home", "away"), TEAMS_TONIGHT, ("24", "25"), strict=True)
                ]
            }
        ],
    }
    options, requests = site(
        {"events": [event]},
        box(TABLES, EMPTY),
        roster(("8", "Justin Herbert")),
        dressed((8, True, False)),
        roster(("5", "Kyle Juszczyk"), ("6", "George Kittle"), ("7", "Ricky Pearsall")),
        dressed((5, True, False), (6, False, True)),
    )
    espn = Espn(NFL, **options)
    outcome = grade(
        clean_engine, {"basketball_nba": None, NFL: espn}, timezone=ET, now=KICKOFF + timedelta(hours=8)
    )
    assert (outcome.bets, outcome.not_found, outcome.errors) == (7, ["Kyle Williams"], [])
    with Session(clean_engine) as session:
        rows = session.scalars(select(PracticeBet).order_by(PracticeBet.id)).all()
        assert [(row.result, row.actual_value and int(row.actual_value)) for row in rows] == [
            ("won", 3),
            ("lost", 51),
            ("won", 0),
            ("won", 0),
            ("void", None),
            ("void", None),
            ("not_found", None),
        ]
    assert requests[0].url.path.endswith("/football/nfl/scoreboard")
    assert requests[0].url.params["dates"] == f"{date(2026, 12, 17):%Y%m%d}"


def test_the_report_keeps_the_sports_apart():
    nfl = report.Rating(1, ("a",), NFL, "game", 0.04, -110, False, "won")
    nba = replace(nfl, id=2, sport="basketball_nba", result="lost")
    text = "\n".join(report.describe([nfl, nba]))
    assert text.index("NFL\nRatings: 1 won") < text.index("NBA\nRatings: 1 lost")
    assert "NFL" not in "\n".join(report.describe([nfl]))
