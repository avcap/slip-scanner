from datetime import datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from slip_scanner.collector.board import AppLine, pull_boards
from slip_scanner.collector.collect import OddsSource, collect, collect_now
from slip_scanner.collector.config import CollectorConfig, SourceConfig
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame
from slip_scanner.comparison.run import compare_run
from slip_scanner.comparison.text import describe
from slip_scanner.db.models import CollectorRun, PracticeBet, PracticePick, PropSnapshot, Sportsbook
from slip_scanner.payouts import AppPayouts, Entry, load_payouts

ET = ZoneInfo("America/New_York")
CONFIG_FOLDER = Path(__file__).parents[1] / "config"
CONFIG = CollectorConfig.load(CONFIG_FOLDER / "collector.yaml")
PAYOUTS = load_payouts(CONFIG_FOLDER / "payouts.yaml")
TIP = datetime(2026, 12, 17, 19, 10, tzinfo=ET)
MORNING = datetime(2026, 12, 17, 10, tzinfo=ET)
TEAMS = ("Indiana Pacers", "Portland Trail Blazers")
POINTS = ("player_points",)


class Book:
    """A free book that shows one set of prices per read. The last one stays up."""

    sport, usage = "basketball_nba", None

    def __init__(self, key, *reads, cost=0):
        self.key, self.reads, self.cost = key, list(reads), cost
        self.calls = []
        self.schedule = [ScheduledGame(f"{key}-1", *TEAMS, TIP)]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def games(self, start, end):
        return [game for game in self.schedule if start <= game.starts_at <= end]

    def props_cost(self, markets, books):
        return self.cost

    def props(self, game_id, markets, books):
        self.calls.append((game_id, tuple(markets)))
        prices = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        if isinstance(prices, Exception):
            raise prices
        return [
            PropQuote(self.key, self.key.title(), market, player, Decimal(line), over, under, None)
            for market, player, line, over, under in prices
            if market in markets
        ]


def points(over, under, *, player="Baylor Scheierman", line="9.5", stat="player_points"):
    return (stat, player, line, over, under)


FAIR = [points(114, -144)]
GOOD = [points(-113, -113)]  # The under is worth about +5%.
BAD = [points(-110, -150)]


def sources(*books):
    return [
        OddsSource(book, SourceConfig(books=(book.key,), markets=CONFIG.sources["fanduel"].markets))
        for book in books
    ]


def ticking(now):
    """A clock that moves on by a second each time it is read."""
    seconds = count()
    return lambda: now + timedelta(seconds=next(seconds))


def compare_now(engine, *books, apps=(), now=MORNING, **options):
    items, clock = sources(*books), ticking(now)
    boards = pull_boards(engine, apps, clock=clock)
    results = [collect_now(engine, source, clock=clock) for source in items]
    return compare_run(engine, items, CONFIG, PAYOUTS, results, boards, clock=clock, **options)


def log(engine):
    with Session(engine) as session:
        return session.scalars(select(PracticeBet).order_by(PracticeBet.id)).all()


def test_a_good_bet_is_flagged_only_after_a_second_look(clean_engine):
    pinnacle, fanduel = Book("pinnacle", FAIR), Book("fanduel", GOOD, [points(-113, -115)])
    report = compare_now(clean_engine, pinnacle, fanduel)
    [bet] = report.flagged
    assert (bet.side, bet.odds, report.dropped, report.errors) == ("under", -115, [], [])
    assert len(pinnacle.calls) == len(fanduel.calls) == 2

    ratings = log(clean_engine)
    assert report.logged == len(ratings) == 4  # Both sides, on both looks.
    assert [rating.flagged for rating in ratings].count(True) == 1
    flagged = next(rating for rating in ratings if rating.flagged)
    assert (flagged.side, flagged.result, flagged.minimum_value) == ("under", "pending", 0.03)
    assert flagged.price_snapshot_id == bet.price.snapshot_id
    assert flagged.value == pytest.approx(bet.value)


def test_the_second_look_reads_only_the_games_and_stats_that_need_it(clean_engine):
    fair = [*FAIR, points(-110, -110, stat="player_assists", line="4.5")]
    offer = [*GOOD, points(-110, -110, stat="player_assists", line="4.5")]
    pinnacle, fanduel = Book("pinnacle", fair), Book("fanduel", offer)
    for book in (pinnacle, fanduel):
        book.schedule.append(ScheduledGame(f"{book.key}-2", "Denver Nuggets", "Atlanta Hawks", TIP))
    other = [points(-110, -110, player="Jamal Murray")]
    pinnacle.reads = [fair, other, fair]
    fanduel.reads = [offer, other, offer]
    compare_now(clean_engine, pinnacle, fanduel)
    assert pinnacle.calls[2:] == [("pinnacle-1", POINTS)]
    assert fanduel.calls[2:] == [("fanduel-1", POINTS)]


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        (BAD, "now worth"),
        ([points(-113, -113, line="10.5")], "the lines no longer match: 10.5, and 9.5 at the fair book"),
        ([], "no longer offered"),
        (ProviderError("HTTP 403", fatal=True), "could not be read again"),
    ],
)
def test_a_bet_that_does_not_hold_up_is_dropped(clean_engine, second, reason):
    report = compare_now(clean_engine, Book("pinnacle", FAIR), Book("fanduel", GOOD, second))
    assert report.flagged == []
    assert [item.reason.startswith(reason) for item in report.dropped] == [True]
    assert not any(rating.flagged for rating in log(clean_engine))
    assert bool(report.errors) == isinstance(second, Exception)


def test_nothing_is_flagged_when_the_fair_book_cannot_be_read_again(clean_engine):
    report = compare_now(
        clean_engine, Book("pinnacle", FAIR, ProviderError("HTTP 502")), Book("fanduel", GOOD)
    )
    assert (report.flagged, len(report.dropped), len(report.errors)) == ([], 1, 1)


def test_the_second_look_never_spends_credits(clean_engine):
    pinnacle, fanduel = Book("pinnacle", FAIR), Book("fanduel", GOOD)
    items = sources(pinnacle, fanduel)
    results = [collect_now(clean_engine, source, clock=lambda: MORNING) for source in items]
    fanduel.cost = 1
    report = compare_run(clean_engine, items, CONFIG, PAYOUTS, results, [], clock=lambda: MORNING)
    assert (report.flagged, report.errors) == ([], ["fanduel cannot be read again for free"])
    assert len(fanduel.calls) == 1


def test_no_second_look_when_nothing_reaches_the_cut_off(clean_engine):
    pinnacle, fanduel = Book("pinnacle", FAIR), Book("fanduel", BAD)
    report = compare_now(clean_engine, pinnacle, fanduel)
    assert (report.flagged, report.dropped, report.logged) == ([], [], 2)
    assert len(pinnacle.calls) == len(fanduel.calls) == 1


def test_unchanged_prices_are_still_compared_but_not_logged_again(clean_engine):
    """Nothing is saved on the second run, and the comparison must not notice."""
    books = Book("pinnacle", FAIR), Book("fanduel", BAD)
    runs = [compare_now(clean_engine, *books, now=MORNING + timedelta(minutes=2 * n)) for n in range(3)]
    assert [(len(run.comparison.rated), run.logged) for run in runs] == [(2, 2), (2, 0), (2, 0)]
    assert len(log(clean_engine)) == 2


def test_a_change_at_either_book_logs_a_new_rating(clean_engine):
    pinnacle = Book("pinnacle", [points(-110, -110)], [points(-112, -108)])
    fanduel = Book("fanduel", BAD, BAD, [points(-112, -150)])
    runs = [
        compare_now(clean_engine, pinnacle, fanduel, now=MORNING + timedelta(minutes=n)) for n in range(4)
    ]
    assert [run.logged for run in runs] == [2, 2, 2, 0]


def test_a_flag_is_kept_when_neither_price_changed_for_the_second_look(clean_engine):
    """Both looks then point to the same two saved prices, so to the same rating."""
    report = compare_now(clean_engine, Book("pinnacle", FAIR), Book("fanduel", GOOD))
    assert (len(report.flagged), report.logged) == (1, 2)
    assert [(rating.side, rating.flagged) for rating in log(clean_engine)] == [
        ("under", True),
        ("over", False),
    ]


def test_prices_from_an_older_run_are_not_compared(clean_engine):
    pinnacle, fanduel = sources(Book("pinnacle", FAIR), Book("fanduel", GOOD))
    collect_now(clean_engine, pinnacle, clock=lambda: MORNING)
    result = collect_now(clean_engine, fanduel, clock=lambda: MORNING + timedelta(minutes=15))
    report = compare_run(
        clean_engine, [pinnacle, fanduel], CONFIG, PAYOUTS, [result], [], clock=lambda: MORNING
    )
    assert (report.comparison.rated, log(clean_engine)) == ([], [])
    assert len(report.comparison.games_without_fair_price) == 1


def test_free_books_are_read_together_when_one_posts_late(clean_engine):
    """FanDuel posts at 10:00 and Pinnacle at 10:15. FanDuel has to be read again for a fair comparison."""
    pinnacle, fanduel = Book("pinnacle", [], FAIR), Book("fanduel", GOOD)
    items = sources(pinnacle, fanduel)
    ticks = [
        collect(clean_engine, items, CONFIG, clock=lambda now=MORNING + timedelta(minutes=minutes): now)
        for minutes in (0, 15, 30)
    ]
    collected = [[len(source.prices) for source in tick.sources] for tick in ticks]
    assert collected == [[0, 1], [1, 1], [0, 0]]
    assert (len(pinnacle.calls), len(fanduel.calls)) == (2, 2)
    with Session(clean_engine) as session:
        assert set(session.scalars(select(CollectorRun.pull))) == {"morning"}
    report = compare_run(clean_engine, items, CONFIG, PAYOUTS, ticks[1].sources, [], clock=lambda: MORNING)
    assert len(report.flagged) == 1


def test_a_source_that_costs_credits_is_not_read_again(clean_engine):
    late, paid = Book("pinnacle", [], FAIR), Book("fanduel", GOOD, cost=1)
    items = sources(late, paid)
    items[1] = OddsSource(paid, items[1].config.model_copy(update={"monthly_credits": 500}))
    for minutes in (0, 15):
        collect(clean_engine, items, CONFIG, clock=lambda now=MORNING + timedelta(minutes=minutes): now)
    assert len(paid.calls) <= 1


def test_a_second_run_logs_only_the_app_picks_that_changed(clean_engine):
    pinnacle = Book("pinnacle", [points(-110, -110)], [points(-110, -110)], [points(-112, -108)])
    runs = [
        compare_now(clean_engine, pinnacle, apps=[App()], now=MORNING + timedelta(minutes=n))
        for n in range(4)
    ]
    assert [run.logged_picks for run in runs] == [1, 0, 1, 0]
    with Session(clean_engine) as session:
        first, second = session.scalars(select(PracticePick).order_by(PracticePick.id)).all()
    assert (first.board_line_id, first.side) == (second.board_line_id, second.side)
    # 50% x 1.06 against the 53.45% that a 2-pick entry at 3.5x needs.
    assert (first.side, first.fair_multiplicative) == ("under", 0.5)
    assert first.needs == pytest.approx(0.53452 / 1.06, abs=1e-4)


def test_app_picks_are_also_logged_by_the_other_fair_books_each_by_itself(clean_engine):
    pinnacle, fanduel = Book("pinnacle", [points(-110, -110)]), Book("fanduel", [points(-130, 100)])
    only = compare_now(clean_engine, pinnacle, fanduel, apps=[App()])
    assert only.logged_picks == 1
    later = MORNING + timedelta(minutes=5)
    both = compare_now(
        clean_engine, pinnacle, fanduel, apps=[App()], now=later, also_rate_by=("pinnacle", "fanduel")
    )
    assert both.logged_picks == 1
    with Session(clean_engine) as session:
        by_book = dict(
            session.execute(
                select(Sportsbook.key, PracticePick.fair_multiplicative)
                .join(PropSnapshot, PropSnapshot.id == PracticePick.fair_snapshot_id)
                .join(Sportsbook, Sportsbook.id == PropSnapshot.sportsbook_id)
            ).all()
        )
    # The under pays more, so it is the better side at both. FanDuel's own fair chance of it, not Pinnacle's.
    assert by_book["pinnacle"] == 0.5
    assert by_book["fanduel"] == pytest.approx(0.4694, abs=1e-3)


class App:
    key, sport = "underdog", "basketball_nba"

    def lines(self):
        game = ScheduledGame("u1", *TEAMS, TIP - timedelta(minutes=10))
        stats = [("points", "9.5"), ("points", "8.5"), ("rebounds", "4.5")]
        return [
            AppLine(game, "Baylor Scheierman", stat, Decimal(line), Decimal("0.9"), Decimal("1.06"))
            for stat, line in stats
        ]


def test_what_is_printed(clean_engine):
    offers = [
        *GOOD,
        points(-110, -110, player="Cam Thomas"),
        points(-105, -125, player="Jayson Tatum", line="28.5"),
    ]
    fair = [
        *FAIR,
        points(-110, -110, player="Cameron Thomas"),
        points(-115, -115, player="Jayson Tatum", line="27.5"),
    ]
    report = compare_now(clean_engine, Book("pinnacle", fair), Book("fanduel", offers), apps=[App()])
    text = "\n".join(describe(report, CONFIG, PAYOUTS))
    for expected in [
        "Practice log: 2 ratings and 1 app picks added.\nPinnacle's prices were 0 to 0 minutes old.",
        "WORTH 3.0% OR MORE, CHECKED TWICE: 1\n  FanDuel: Baylor Scheierman UNDER 9.5 points at -113",
        "edge +5.2% (fair chance 55.8%; Pinnacle's price was 0 min old;",
        # Only the better side is listed.
        "FANDUEL, BEST FIRST: 1 picks",
        "   +5.2%   55.8%   53.1%  Baylor Scheierman UNDER 9.5 points at -113 (Blazers at Pacers,",
        "Portland Trail Blazers at Indiana Pacers, Thu 7:10 PM)",
        "Jayson Tatum points: FanDuel 28.5 (over -105, under -125); Pinnacle 27.5 (over -115, under -115)",
        "Baylor Scheierman points: Underdog 8.5; Pinnacle 9.5",
        "UNDERDOG, BEST FIRST: 1 picks",
        "  +10.7%   55.8%   50.4%  Baylor Scheierman UNDER 9.5 points, pays 1.06 times the normal amount",
        "Two picks from the same game can pay less.",
        "FanDuel has Cam Thomas; Pinnacle has Cameron Thomas",
    ]:
        assert expected in text
    assert "pays 1 times" not in text

    without = "\n".join(describe(report, CONFIG, {}))
    assert "       -   55.8%       -  Baylor Scheierman UNDER 9.5 points, pays 1.06 times" in without

    entry = Entry(name="6-pick", picks=6, pays={6: 37.5})
    verified = AppPayouts(verified=True, source="the app", entries=(entry,))
    text = "\n".join(describe(report, CONFIG, {"underdog": verified}))
    # 55.8% x 1.06 against the 54.66% that the entry needs at normal pay.
    assert "   +8.2%   55.8%   51.6%  Baylor Scheierman UNDER 9.5 points, pays 1.06 times" in text
    assert "NOT CHECKED" not in text


def test_the_list_shows_the_newest_price(clean_engine):
    both = [*GOOD, points(-113, -113, player="Jayson Tatum")]
    fair = [*FAIR, points(114, -144, player="Jayson Tatum")]
    offers = Book("fanduel", both, [points(-113, -130)])  # One gets worse, and one is taken down.
    report = compare_now(clean_engine, Book("pinnacle", fair), offers)
    text = "\n".join(describe(report, CONFIG, PAYOUTS))
    listed = text.split("FANDUEL, BEST FIRST: ")[1]
    assert listed.startswith("1 picks")
    assert "Baylor Scheierman UNDER 9.5 points at -130" in listed
    assert "None right now." in text
    assert len(report.dropped) == 2
