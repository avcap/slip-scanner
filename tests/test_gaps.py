"""A book's number beside the app's: a strategy of its own, logged and graded for each book by itself."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count
from zoneinfo import ZoneInfo

from sqlalchemy import text

from slip_scanner.collector import store
from slip_scanner.collector.board import AppLine, pull_boards
from slip_scanner.collector.provider import PropQuote, ScheduledGame
from slip_scanner.practice import gaps
from slip_scanner.practice.espn import GameResult, GameState, PlayerResult

ET = ZoneInfo("America/New_York")
TEAMS = ("Boston Celtics", "Washington Wizards")
TIP = datetime(2026, 12, 20, 0, 10, tzinfo=UTC)
EARLY, LATER, AFTER = TIP - timedelta(hours=2), TIP - timedelta(hours=1), TIP + timedelta(hours=8)
D = Decimal
ticks = count(1)


def board(engine, at, *lines):
    """One read of the app's board: (player, stat, number) for each line up."""

    class App:
        key, sport = "underdog", "basketball_nba"

        def lines(self):
            game = ScheduledGame("u1", "BOS Celtics", "WAS Wizards", TIP)
            return [AppLine(game, player, stat, D(line), D(1), D(1)) for player, stat, line in lines]

    pull_boards(engine, [App()], clock=lambda: at)


def prices(engine, book, at, *quotes):
    """One read of a book: (player, market, number, over price, under price) for each number it offers."""
    read_at = at + timedelta(milliseconds=next(ticks))
    with engine.begin() as connection:
        source = store.source_id(connection, "the_odds_api" if book not in ("pinnacle", "fanduel") else book)
        markets = sorted({quote[1] for quote in quotes})
        store.save_prices(
            connection,
            run=store.start_run(connection, source, "manual", read_at),
            source=source,
            game=ScheduledGame(f"{book}-1", *TEAMS, TIP),
            quotes=[
                PropQuote(book, book, market, player, D(line), over, under, None)
                for player, market, line, over, under in quotes
            ],
            markets=markets,
            books=[book],
            read_at=read_at,
        )


def saved(engine):
    with engine.connect() as connection:
        return {(row.player, row.book): row for row in gaps.load(connection)}


def track(engine, now=LATER + timedelta(minutes=30)):
    return gaps.track(engine, timezone=ET, now=now)


class Box:
    """Stands in for ESPN."""

    def __init__(self, *players, state=GameState.FINAL):
        self._players, self.state = players, state

    def games(self, day):
        return [GameResult("e1", *TEAMS, TIP, self.state, ("2", "27"))]

    def players(self, game):
        return [PlayerResult(name, True, {"player_points": points}) for name, points in self._players]

    def rosters(self, game):
        return [PlayerResult("Benched", False)]


def grade(engine, *players, state=GameState.FINAL):
    box = Box(*players, state=state)
    return gaps.grade(engine, {"basketball_nba": box}, timezone=ET, now=AFTER)


def test_the_side_is_the_one_the_books_number_favours(clean_engine):
    board(clean_engine, EARLY, ("Jay", "points", "13.5"), ("Kay", "points", "9.5"), ("Lee", "points", "20.5"))
    prices(
        clean_engine,
        "pinnacle",
        EARLY,
        ("Jay", "player_points", "8.5", -110, -110),
        ("Kay", "player_points", "10.5", -120, 100),
        ("Lee", "player_points", "20.5", -110, -110),
    )

    assert track(clean_engine) == 3

    rows = saved(clean_engine)
    jay, kay, lee = (rows[name, "pinnacle"] for name in ("Jay", "Kay", "Lee"))
    assert (jay.app_line, jay.book_line, jay.side) == (D("13.5"), D("8.5"), "under")
    assert (kay.app_line, kay.book_line, kay.side) == (D("9.5"), D("10.5"), "over")
    assert (kay.over_price, kay.under_price, kay.stat) == (-120, 100, "player_points")
    assert (lee.side, lee.result) == (None, "pending")
    assert (jay.app, jay.home_team, jay.away_team, jay.starts_at) == (
        "underdog",
        "BOS Celtics",
        "WAS Wizards",
        TIP,
    )


def test_each_book_is_kept_by_itself_and_its_main_number_is_the_one_closest_to_even(clean_engine):
    board(clean_engine, EARLY, ("Jay", "points", "9.5"))
    prices(clean_engine, "pinnacle", EARLY, ("Jay", "player_points", "9.5", -110, -110))
    prices(
        clean_engine,
        "bovada",
        EARLY,
        ("Jay", "player_points", "9.5", -200, 150),
        ("Jay", "player_points", "10.5", -125, -105),
        ("Jay", "player_points", "11.5", 110, -140),
    )
    # A book that prices one side only has no number to trust.
    prices(clean_engine, "ballybet", EARLY, ("Jay", "player_points", "12.5", -115, None))

    track(clean_engine)

    rows = saved(clean_engine)
    assert sorted(book for _, book in rows) == ["bovada", "pinnacle"]
    assert rows["Jay", "pinnacle"].side is None
    assert (rows["Jay", "bovada"].book_line, rows["Jay", "bovada"].side) == (D("10.5"), "over")


def test_the_numbers_are_the_last_ones_before_the_game(clean_engine):
    board(clean_engine, EARLY, ("Jay", "points", "13.5"))
    prices(clean_engine, "pinnacle", EARLY, ("Jay", "player_points", "8.5", -110, -110))
    track(clean_engine, now=EARLY + timedelta(minutes=5))
    assert saved(clean_engine)["Jay", "pinnacle"].side == "under"

    # The app comes down to the book's number before the game: there is no gap left.
    board(clean_engine, LATER, ("Jay", "points", "8.5"))
    track(clean_engine)
    assert saved(clean_engine)["Jay", "pinnacle"].side is None

    # What either does once the game has started changes nothing.
    board(clean_engine, TIP + timedelta(minutes=5), ("Jay", "points", "20.5"))
    prices(clean_engine, "pinnacle", TIP + timedelta(minutes=5), ("Jay", "player_points", "30.5", -110, -110))
    track(clean_engine, now=AFTER)
    row = saved(clean_engine)["Jay", "pinnacle"]
    assert (row.app_line, row.book_line, row.side) == (D("8.5"), D("8.5"), None)


def test_a_prop_with_two_app_numbers_or_none_of_the_books_is_left_out(clean_engine):
    board(clean_engine, EARLY, ("Jay", "points", "9.5"), ("Jay", "points", "12.5"), ("Kay", "points", "9.5"))
    prices(clean_engine, "pinnacle", EARLY, ("Jay", "player_points", "8.5", -110, -110))

    assert track(clean_engine) == 0


def test_grading_fills_in_the_final_stat_and_how_the_side_came_out(clean_engine):
    board(
        clean_engine,
        EARLY,
        ("Jay", "points", "13.5"),
        ("Kay", "points", "9.5"),
        ("Lee", "points", "20.5"),
        ("Benched", "points", "5.5"),
    )
    prices(
        clean_engine,
        "pinnacle",
        EARLY,
        ("Jay", "player_points", "8.5", -110, -110),
        ("Kay", "player_points", "10.5", -110, -110),
        ("Lee", "player_points", "20.5", -110, -110),
        ("Benched", "player_points", "4.5", -110, -110),
    )
    track(clean_engine)

    assert grade(clean_engine, ("Jay", 9), ("Kay", 9), ("Lee", 30)) == []

    rows = {player: (row.result, row.actual_value) for (player, _), row in saved(clean_engine).items()}
    assert rows == {"Jay": ("won", 9), "Kay": ("lost", 9), "Lee": ("same", 30), "Benched": ("void", None)}
    # A graded row is final.
    track(clean_engine, now=AFTER)
    assert saved(clean_engine)["Jay", "pinnacle"].result == "won"


def test_a_game_that_is_not_final_waits(clean_engine):
    board(clean_engine, EARLY, ("Jay", "points", "13.5"))
    prices(clean_engine, "pinnacle", EARLY, ("Jay", "player_points", "8.5", -110, -110))
    track(clean_engine)

    grade(clean_engine, ("Jay", 9), state=GameState.UNFINISHED)

    assert saved(clean_engine)["Jay", "pinnacle"].result == "pending"


def test_the_report(clean_engine):
    board(clean_engine, EARLY, ("Jay", "points", "13.5"), ("Kay", "points", "9.5"), ("Lee", "points", "20.5"))
    prices(
        clean_engine,
        "pinnacle",
        EARLY,
        ("Jay", "player_points", "8.5", -110, -110),
        ("Kay", "player_points", "10.5", -110, -110),
        ("Lee", "player_points", "20.5", -110, -110),
    )
    prices(clean_engine, "draftkings", EARLY, ("Jay", "player_points", "12.5", -110, -110))
    track(clean_engine)
    with clean_engine.connect() as connection:
        rows = gaps.load(connection)

    before = list(gaps.describe(rows, first=["pinnacle", "fanduel"], timezone=ET, now=LATER))

    assert "PINNACLE: 3 props. Same number as the app: 1. Different: 2." in before
    assert "  Taking Pinnacle's side where the number differs: none graded yet." in before
    assert "DIFFERENT NUMBERS NOW, games still to start: 2 props. The furthest apart:" in before
    assert before[-2] == (
        "  Jay points (Wizards at Celtics, Sat 7:10 PM): the app 13.5. Pinnacle 8.5, so UNDER 13.5; "
        "DraftKings 12.5, so UNDER 13.5."
    )
    assert (
        before[-1]
        == "  Kay points (Wizards at Celtics, Sat 7:10 PM): the app 9.5. Pinnacle 10.5, so OVER 9.5."
    )

    grade(clean_engine, ("Jay", 9), ("Kay", 9), ("Lee", 30))
    with clean_engine.connect() as connection:
        rows = gaps.load(connection)
    after = list(gaps.describe(rows, first=["pinnacle", "fanduel"], timezone=ET, now=AFTER))

    assert "  Taking Pinnacle's side where the number differs: 2 graded, 1 won, 1 lost: 50% won." in after
    assert "    Different by 1 or less: 1 graded, 0 won, 1 lost: 0% won." in after
    assert "    Different by more than 2: 1 graded, 1 won, 0 lost: 100% won." in after
    assert (
        "  Whose number landed closer to the final stat, of those 2: Pinnacle's 1, the app's 1, level 0."
        in after
    )
    assert "DRAFTKINGS: 1 props. Same number as the app: 0. Different: 1." in after
    assert after[-1] == "No book has a different number from the app's for a game that is still to start."


def test_an_empty_report():
    lines = list(gaps.describe([], first=["pinnacle"], timezone=ET, now=LATER))

    assert lines == ["No book's number has been compared with the app's yet."]


def test_rows_survive_when_their_lines_are_gone(clean_engine):
    board(clean_engine, EARLY, ("Jay", "points", "13.5"))
    prices(clean_engine, "pinnacle", EARLY, ("Jay", "player_points", "8.5", -110, -110))
    track(clean_engine)
    with clean_engine.begin() as connection:
        connection.execute(text("TRUNCATE board_line, prop_snapshot CASCADE"))

    assert track(clean_engine) == 0
    assert saved(clean_engine)["Jay", "pinnacle"].side == "under"
