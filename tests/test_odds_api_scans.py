"""The settings of 2026-12-20: six books from The Odds API, two scans a game, and each scan in the gap log."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_books import NOW, Site
from test_collector import FakeProvider, at
from test_gaps import ET, board
from test_gaps import TIP as GAP_TIP
from typer.testing import CliRunner

from slip_scanner import cli
from slip_scanner.collector import store
from slip_scanner.collector.collect import OddsSource, collect
from slip_scanner.collector.config import CollectorConfig
from slip_scanner.collector.provider import PropQuote, ScheduledGame
from slip_scanner.comparison.run import compare_run
from slip_scanner.db.models import CollectorRun, Game, GameRead
from slip_scanner.payouts import load_payouts
from slip_scanner.practice import gaps

ROOT = Path(__file__).parents[1]
REAL = CollectorConfig.load(ROOT / "config" / "collector.yaml")
PAID = REAL.sources["the_odds_api"]
GAME = ScheduledGame("g1", "Home 1", "Away 1", at(19))
D = Decimal


def reads(engine):
    with Session(engine) as session:
        rows = session.execute(
            select(CollectorRun.pull, GameRead.read_at)
            .join(GameRead, GameRead.collector_run_id == CollectorRun.id)
            .join(Game, Game.id == GameRead.game_id)
            .order_by(GameRead.read_at)
        ).all()
    return [tuple(row) for row in rows]


def test_a_game_is_read_an_hour_before_and_again_in_its_last_five_minutes(clean_engine):
    provider = FakeProvider(GAME, allowance=20000)
    source = OddsSource(provider, PAID)
    for step in range(25):  # Every 5 minutes from 5:02 to 7:02 PM.
        now = at(17, 2) + timedelta(minutes=5 * step)
        collect(clean_engine, [source], REAL, clock=lambda now=now: now)

    assert reads(clean_engine) == [("early", at(18, 2)), ("late", at(18, 57))]
    assert provider.used == 2 * len(PAID.markets) == 20


def test_a_game_first_reached_in_its_last_minutes_is_read_once(clean_engine):
    provider = FakeProvider(GAME, allowance=20000)
    source = OddsSource(provider, PAID)
    for minute in (56, 57, 58):
        collect(clean_engine, [source], REAL, clock=lambda minute=minute: at(18, minute))

    assert reads(clean_engine) == [("late", at(18, 56))]
    assert provider.used == 10


def test_a_scan_that_may_not_spend_takes_no_second_look_and_fails_nothing(clean_engine):
    provider = FakeProvider(GAME, allowance=20000)
    source = OddsSource(provider, PAID)
    tick = collect(clean_engine, [source], REAL, clock=lambda: at(18, 2))
    used = provider.used

    report = compare_run(
        clean_engine,
        [source],
        REAL,
        load_payouts(ROOT / "config" / "payouts.yaml"),
        tick.sources,
        tick.boards,
        clock=lambda: at(18, 2),
    )

    assert report.errors == [] and report.flagged == []
    assert provider.used == used


def prices(engine, pull, moment, *quotes):
    """One read of the paid source by a named pull: (book, player, number, over price, under price)."""
    with engine.begin() as connection:
        source = store.source_id(connection, "the_odds_api")
        store.save_prices(
            connection,
            run=store.start_run(connection, source, pull, moment),
            source=source,
            game=ScheduledGame("o1", "Boston Celtics", "Washington Wizards", GAP_TIP),
            quotes=[
                PropQuote(book, book, "player_points", player, D(line), over, under, None)
                for book, player, line, over, under in quotes
            ],
            markets=["player_points"],
            books=sorted({quote[0] for quote in quotes}),
            read_at=moment,
        )


def test_each_scan_keeps_its_own_numbers_and_the_points_between_them(clean_engine):
    early, late = GAP_TIP - timedelta(minutes=58), GAP_TIP - timedelta(minutes=3)
    board(clean_engine, early - timedelta(seconds=20), ("Jay", "points", "20.5"))
    prices(
        clean_engine,
        "early",
        early,
        ("pinnacle", "Jay", "21.5", -110, -110),
        ("betmgm", "Jay", "20.5", -110, -110),
    )
    board(clean_engine, late - timedelta(seconds=20), ("Jay", "points", "21.5"))
    # BetMGM's price is the same as before, so its read saves no new row: the scan still has its number.
    prices(
        clean_engine,
        "late",
        late,
        ("pinnacle", "Jay", "19.5", -110, -110),
        ("betmgm", "Jay", "20.5", -110, -110),
    )

    saved = gaps.track(clean_engine, timezone=ET, now=GAP_TIP + timedelta(hours=1), scans=("early", "late"))

    assert saved == 6
    with clean_engine.connect() as connection:
        rows = {(row.scan, row.book): row for row in gaps.load(connection)}
    numbers = {key: (row.app_line, row.book_line, row.difference, row.side) for key, row in rows.items()}
    assert numbers == {
        ("early", "pinnacle"): (D("20.5"), D("21.5"), D("1"), "over"),
        ("early", "betmgm"): (D("20.5"), D("20.5"), D("0"), None),
        ("late", "pinnacle"): (D("21.5"), D("19.5"), D("-2"), "under"),
        ("late", "betmgm"): (D("21.5"), D("20.5"), D("-1"), "under"),
        ("last", "pinnacle"): (D("21.5"), D("19.5"), D("-2"), "under"),
        ("last", "betmgm"): (D("21.5"), D("20.5"), D("-1"), "under"),
    }

    lines = list(
        gaps.describe(list(rows.values()), first=["pinnacle"], timezone=ET, now=GAP_TIP + timedelta(hours=1))
    )
    assert "=== AT THE EARLY SCAN ===" in lines and "=== AT THE LATE SCAN ===" in lines
    assert "=== AS THEY LAST STOOD BEFORE EACH GAME ===" in lines
    assert lines.index("=== AT THE EARLY SCAN ===") < lines.index("=== AT THE LATE SCAN ===")


def lag_lines(engine, early_quotes, late_quotes, *, late_app="20.5"):
    early, late = GAP_TIP - timedelta(minutes=58), GAP_TIP - timedelta(minutes=3)
    board(engine, early - timedelta(seconds=20), ("Jay", "points", "20.5"))
    prices(engine, "early", early, *((q[0], "Jay", *q[1:]) for q in early_quotes))
    board(engine, late - timedelta(seconds=20), ("Jay", "points", late_app))
    prices(engine, "late", late, *((q[0], "Jay", *q[1:]) for q in late_quotes))
    now = GAP_TIP - timedelta(minutes=1)
    gaps.track(engine, timezone=ET, now=now, scans=("early", "late"))
    with engine.connect() as connection:
        rows = gaps.load(connection)
    found = gaps.lags(rows, "early", "late")
    lines = list(gaps.describe(rows, first=["pinnacle"], timezone=ET, now=now, looks=("early", "late")))
    return found, lines


def test_a_line_lag_is_a_book_moving_further_away_while_the_app_stands_still(clean_engine):
    found, lines = lag_lines(
        clean_engine,
        [("pinnacle", "21.5", -110, -110), ("betmgm", "21.5", -110, -110)],
        [("pinnacle", "22.5", -110, -110), ("betmgm", "21.5", -110, -110)],
    )

    [lag] = found
    assert sorted(row.book for row in lag.apart) == ["betmgm", "pinnacle"]
    assert [(row.book, was, row.book_line) for row, was in lag.moved] == [("pinnacle", D("21.5"), D("22.5"))]
    assert lag.row.side == "over"
    assert "1 props. Taking the books' side: none graded yet." in lines
    assert (
        "  Jay points (Wizards at Celtics, Sat 7:10 PM): the app stayed at 20.5. "
        "Pinnacle 21.5 to 22.5. So OVER 20.5."
    ) in lines


@pytest.mark.parametrize(
    ("early", "late", "late_app"),
    [
        # The app's number moved too.
        ([("pinnacle", "21.5", -110, -110)], [("pinnacle", "22.5", -110, -110)], "21.5"),
        # No book moved.
        ([("pinnacle", "21.5", -110, -110)], [("pinnacle", "21.5", -110, -110)], "20.5"),
        # The book moved back toward the app.
        ([("pinnacle", "22.5", -110, -110)], [("pinnacle", "21.5", -110, -110)], "20.5"),
        # One book moved further and another moved back.
        (
            [("pinnacle", "21.5", -110, -110), ("betmgm", "22.5", -110, -110)],
            [("pinnacle", "22.5", -110, -110), ("betmgm", "21.5", -110, -110)],
            "20.5",
        ),
        # The books point opposite ways.
        (
            [("pinnacle", "21.5", -110, -110), ("betmgm", "19.5", -110, -110)],
            [("pinnacle", "22.5", -110, -110), ("betmgm", "19.5", -110, -110)],
            "20.5",
        ),
    ],
)
def test_what_is_not_a_line_lag(clean_engine, early, late, late_app):
    found, lines = lag_lines(clean_engine, early, late, late_app=late_app)

    assert found == []
    assert "None yet." in lines


def test_a_scan_that_never_read_a_game_has_no_row_for_it(clean_engine):
    early = GAP_TIP - timedelta(minutes=58)
    board(clean_engine, early - timedelta(seconds=20), ("Jay", "points", "20.5"))
    prices(clean_engine, "early", early, ("pinnacle", "Jay", "21.5", -110, -110))

    gaps.track(clean_engine, timezone=ET, now=GAP_TIP + timedelta(hours=1), scans=("early", "late"))

    with clean_engine.connect() as connection:
        assert sorted(row.scan for row in gaps.load(connection)) == ["early", "last"]


@pytest.fixture
def run(clean_engine, monkeypatch, tmp_path):
    """The real settings, with The Odds API and the apps stood in for."""
    monkeypatch.setenv("DATABASE_URL", clean_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ODDS_API_KEY", "k")
    monkeypatch.setattr(cli, "STATE_FOLDER", tmp_path)
    paid = Site(
        "the_odds_api",
        cost=10,
        quotes=[
            ("pinnacle", "player_points", "Jay", "9.5", -110, -110),
            ("betmgm", "player_points", "Jay", "9.5", -150, 125),
            ("betrivers", "player_rebounds", "Kay", "6.5", -150, 125),
            ("fanduel", "player_assists", "Elle", "4.5", -150, 125),
        ],
    )
    monkeypatch.setitem(cli.PROVIDERS, "the_odds_api", lambda settings, sport: paid)
    for free in ("pinnacle", "fanduel"):
        monkeypatch.setitem(cli.PROVIDERS, free, lambda settings, sport: pytest.fail("read a free site"))
    lines = [("Jay", "points", "9.5"), ("Kay", "rebounds", "6.5"), ("Elle", "assists", "4.5")]
    monkeypatch.setattr(cli, "APPS", {key: lambda sport, key=key: Site(key, lines=lines) for key in cli.APPS})
    monkeypatch.setattr(cli, "utc_now", lambda: NOW)
    monkeypatch.chdir(ROOT)

    def run(*arguments):
        return CliRunner().invoke(cli.app, list(arguments))

    run.paid = paid
    return run


def test_the_checker_reads_the_six_books_once_and_any_of_them_can_pass_a_leg(run):
    listed = run("slip")

    assert listed.exit_code == 0, listed.output
    assert run.paid.read == 1
    assert "the_odds_api manual: 1 games due, 1 collected" in listed.output
    assert "the_odds_api credits this month: 80 used, 420 remaining" in listed.output
    assert "LEGS THAT PASS THE RULES on Underdog: 2." in listed.output
    assert "Jay OVER 9.5 points: passed by BetMGM." in listed.output
    assert "Kay OVER 6.5 rebounds: passed by BetRivers." in listed.output
    # FanDuel is not one of the six, so its number passes nothing.
    assert "Elle" not in listed.output

    checked = run("slip", "--legs", "1,2", "--payout", "3.5", "--balance", "130", "--stake", "1")
    assert checked.exit_code == 0, checked.output
    assert "OK TO PLACE" in checked.output
    assert run.paid.read == 2


@pytest.mark.parametrize("option", ["--keep-watching", "--wait"])
def test_reading_again_and_again_is_turned_off_while_the_books_cost_credits(run, option):
    result = run("slip", option)

    assert result.exit_code != 0
    assert "turned off: every read of the fair books costs credits" in result.output
    assert run.paid.read == 0


def test_the_watch_is_turned_off_and_reads_nothing(run):
    result = run("watch")

    assert result.exit_code == 1
    assert "The watch is turned off: every source in config/collector.yaml costs credits." in result.output
    assert run.paid.read == 0


def test_the_free_list_says_it_needs_credits_and_reads_nothing(run):
    result = run("compare")

    assert result.exit_code == 1
    assert "costs credits. Add --credits" in result.output
    assert run.paid.read == 0
