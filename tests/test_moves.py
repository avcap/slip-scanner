from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from slip_scanner.collector import store
from slip_scanner.collector.board import AppLine, pull_boards
from slip_scanner.collector.provider import PropQuote, ScheduledGame
from slip_scanner.db.models import PracticePick
from slip_scanner.matching import STATS
from slip_scanner.practice import moves
from slip_scanner.practice.moves import Change, Move, judge

ET = ZoneInfo("America/New_York")
TIP = datetime(2026, 12, 20, 0, 10, tzinfo=UTC)
FLAGGED = TIP - timedelta(hours=1)
D = Decimal
prices = count(1)


def change(line, over, under, minutes, *, removed=False):
    def money(value):
        return None if value is None else D(value)

    return Change(D(line), money(over), money(under), removed, FLAGGED + timedelta(minutes=minutes))


@pytest.mark.parametrize(
    ("side", "changes", "mark", "line", "multiplier"),
    [
        ("over", [], "flat", None, None),
        # The same line, that side's payout cut: the app now agrees with the flag.
        ("over", [change("8.5", "0.91", "1.1", 5)], "green", "8.5", "0.91"),
        ("over", [change("8.5", "1.2", "0.9", 5)], "red", "8.5", "1.2"),
        ("under", [change("8.5", "0.91", "1.1", 5)], "red", "8.5", "1.1"),
        # Only the other side's payout changed.
        ("over", [change("8.5", "1.06", "0.9", 5)], "flat", None, None),
        # A payout that went down and came back is no move.
        ("over", [change("8.5", "0.91", "1.1", 5), change("8.5", "1.06", "1", 9)], "flat", None, None),
        # That side taken down, the other left up.
        ("over", [change("8.5", None, "1", 5)], "green", "8.5", None),
        # The line itself moved.
        (
            "over",
            [change("8.5", None, None, 5, removed=True), change("9.5", "1", "1", 5)],
            "green",
            "9.5",
            "1",
        ),
        (
            "under",
            [change("8.5", None, None, 5, removed=True), change("9.5", "1", "1", 5)],
            "red",
            "9.5",
            "1",
        ),
        ("over", [change("8.5", None, None, 5, removed=True), change("7.5", "1", "1", 5)], "red", "7.5", "1"),
        # The whole prop taken down says nothing about the side.
        ("over", [change("8.5", None, None, 5, removed=True)], "flat", None, None),
        # A line moved away and back to where it was.
        (
            "over",
            [
                change("8.5", None, None, 5, removed=True),
                change("9.5", "1", "1", 5),
                change("9.5", None, None, 9, removed=True),
                change("8.5", "1.06", "1", 9),
            ],
            "flat",
            None,
            None,
        ),
    ],
)
def test_judge(side, changes, mark, line, multiplier):
    move = judge(side, D("8.5"), D("1.06"), changes)

    assert move.mark == mark
    assert move.line == (None if line is None else D(line))
    assert move.multiplier == (None if multiplier is None else D(multiplier))
    assert (move.at is None) == (mark == "flat")


def test_a_side_the_app_never_priced_is_flat():
    assert judge("over", D("8.5"), None, [change("8.5", "1.2", "1", 5)]) == Move("flat")


def board(engine, at, *lines, game="u1", tip=TIP):
    """One read of the app's board: (player, line, over multiplier, under multiplier) for each line up."""

    class App:
        key, sport = "underdog", "basketball_nba"

        def lines(self):
            scheduled = ScheduledGame(game, "BOS Celtics", "WAS Wizards", tip)
            return [
                AppLine(scheduled, player, "points", D(line), D(over), D(under))
                for player, line, over, under in lines
            ]

    [read] = pull_boards(engine, [App()], clock=lambda: at)
    return {(line.player, line.line): row for line, row in read.row_ids.items()}


def rate(engine, row, side, at, *, book="pinnacle", chance=0.57, needs=0.5345, result=None, series="normal"):
    """Log one rating of an app line by one book's price."""
    market = STATS["basketball_nba"]["points"]
    read_at = at + timedelta(milliseconds=next(prices))
    with engine.begin() as connection:
        source = store.source_id(connection, book)
        [fair] = store.save_prices(
            connection,
            run=store.start_run(connection, source, "manual", read_at),
            source=source,
            game=ScheduledGame("p1", "Boston Celtics", "Washington Wizards", TIP),
            quotes=[
                PropQuote(book, book.title(), market, f"Player {next(prices)}", D("8.5"), -110, -110, None)
            ],
            markets=[market],
            books=[book],
            read_at=read_at,
        )
        graded = (
            {}
            if result is None
            else {"result": result, "actual_value": 9, "graded_at": TIP + timedelta(hours=8)}
        )
        connection.execute(
            PracticePick.__table__.insert().values(
                board_line_id=row,
                fair_snapshot_id=fair.snapshot_id,
                fair_captured_at=fair.snapshot_at,
                side=side,
                fair_multiplicative=chance,
                fair_power=chance + 0.01,
                needs=needs,
                rated_at=at,
                series=series,
                **graded,
            )
        )


def flags(engine):
    with engine.connect() as connection:
        return moves.load(connection)


def track(engine):
    return moves.track(engine, minimum=0.03, books=["pinnacle", "fanduel"])


def minutes(count):
    return FLAGGED + timedelta(minutes=count)


def test_a_leg_is_flagged_once_at_its_first_rating_over_the_minimum(clean_engine):
    rows = board(clean_engine, minutes(-20), ("Jay", "8.5", "1.06", "1"))
    row = rows["Jay", D("8.5")]
    rate(clean_engine, row, "over", minutes(-15), chance=0.54)
    rate(clean_engine, row, "over", minutes(-10), book="fanduel", chance=0.52)
    rate(clean_engine, row, "over", minutes(0), chance=0.57)
    rate(clean_engine, row, "over", minutes(5), chance=0.6)
    rate(clean_engine, row, "under", minutes(5), chance=0.4)

    assert track(clean_engine) == 1

    [flag] = flags(clean_engine)
    assert (flag.app, flag.player, flag.stat, flag.side) == ("underdog", "Jay", "points", "over")
    assert (flag.game, flag.starts_at) == ("WAS Wizards at BOS Celtics", TIP)
    assert (flag.line, flag.multiplier, flag.flagged_at) == (D("8.5"), D("1.06"), minutes(0))
    assert flag.pinnacle_edge == pytest.approx(0.57 / 0.5345 - 1)
    assert flag.fanduel_edge == pytest.approx(0.52 / 0.5345 - 1)
    assert (flag.mark, flag.moved_at, flag.result) == ("flat", None, "pending")


def test_either_book_and_either_series_can_flag(clean_engine):
    rows = board(clean_engine, minutes(-20), ("Jay", "8.5", "1.06", "1"))
    rate(clean_engine, rows["Jay", D("8.5")], "under", minutes(0), book="fanduel", series="synced")

    track(clean_engine)

    [flag] = flags(clean_engine)
    assert (flag.side, flag.pinnacle_edge) == ("under", None)
    assert flag.fanduel_edge == pytest.approx(0.57 / 0.5345 - 1)


def test_a_rating_after_the_game_started_does_not_flag(clean_engine):
    rows = board(clean_engine, minutes(-20), ("Jay", "8.5", "1.06", "1"))
    rate(clean_engine, rows["Jay", D("8.5")], "over", TIP + timedelta(minutes=1))

    assert track(clean_engine) == 0
    assert flags(clean_engine) == []


def test_the_mark_follows_the_app_until_the_game_starts(clean_engine):
    rows = board(clean_engine, minutes(-20), ("Jay", "8.5", "1.06", "1"), ("Kay", "8.5", "1", "1"))
    rate(clean_engine, rows["Jay", D("8.5")], "over", minutes(0))
    rate(clean_engine, rows["Kay", D("8.5")], "over", minutes(0))
    track(clean_engine)
    assert [flag.mark for flag in flags(clean_engine)] == ["flat", "flat"]

    board(clean_engine, minutes(10), ("Jay", "8.5", "0.91", "1.1"), ("Kay", "7.5", "1", "1"))
    track(clean_engine)

    jay, kay = sorted(flags(clean_engine), key=lambda flag: flag.player)
    assert (jay.mark, jay.moved_at, jay.moved_line, jay.moved_multiplier) == (
        "green",
        minutes(10),
        D("8.5"),
        D("0.91"),
    )
    assert (kay.mark, kay.moved_at, kay.moved_line, kay.moved_multiplier) == (
        "red",
        minutes(10),
        D("7.5"),
        D("1"),
    )

    # The game has started: what the app does now is not a move before the game.
    board(clean_engine, TIP + timedelta(minutes=1), ("Jay", "8.5", "1.5", "0.7"))
    track(clean_engine)
    assert sorted(flag.mark for flag in flags(clean_engine)) == ["green", "red"]


def test_a_move_before_the_flag_does_not_count(clean_engine):
    board(clean_engine, minutes(-30), ("Jay", "8.5", "1.2", "0.9"))
    rows = board(clean_engine, minutes(-20), ("Jay", "8.5", "1.06", "1"))
    rate(clean_engine, rows["Jay", D("8.5")], "over", minutes(0))

    track(clean_engine)

    assert [flag.mark for flag in flags(clean_engine)] == ["flat"]


def test_the_result_is_filled_in_once_the_leg_is_graded(clean_engine):
    rows = board(clean_engine, minutes(-20), ("Jay", "8.5", "1.06", "1"))
    rate(clean_engine, rows["Jay", D("8.5")], "over", minutes(0))
    track(clean_engine)
    with clean_engine.begin() as connection:
        connection.execute(
            text("UPDATE practice_pick SET result = 'won', actual_value = 11, graded_at = :at"),
            {"at": TIP + timedelta(hours=8)},
        )

    track(clean_engine)

    assert [flag.result for flag in flags(clean_engine)] == ["won"]


def test_a_saved_flag_is_kept_when_its_first_rating_is_gone(clean_engine):
    rows = board(clean_engine, minutes(-20), ("Jay", "8.5", "1.06", "1"))
    row = rows["Jay", D("8.5")]
    rate(clean_engine, row, "over", minutes(0))
    rate(clean_engine, row, "over", minutes(5), chance=0.6)
    track(clean_engine)
    board(clean_engine, minutes(10), ("Jay", "8.5", "0.91", "1.1"))
    track(clean_engine)
    with clean_engine.begin() as connection:
        connection.execute(text("DELETE FROM practice_pick WHERE rated_at = :at"), {"at": minutes(0)})

    board(clean_engine, minutes(20), ("Jay", "8.5", "1.3", "0.8"))
    assert track(clean_engine) == 1

    [flag] = flags(clean_engine)
    assert (flag.flagged_at, flag.mark, flag.moved_multiplier) == (minutes(0), "green", D("0.91"))


def test_the_report(clean_engine):
    rows = board(
        clean_engine,
        minutes(-20),
        ("Jay", "8.5", "1.06", "1"),
        ("Kay", "8.5", "1", "1"),
        ("Lee", "8.5", "1", "1"),
    )
    rate(clean_engine, rows["Jay", D("8.5")], "over", minutes(0), result="won")
    rate(clean_engine, rows["Kay", D("8.5")], "under", minutes(1), result="lost")
    rate(clean_engine, rows["Lee", D("8.5")], "over", minutes(2), book="fanduel")
    board(
        clean_engine,
        minutes(10),
        ("Jay", "8.5", "0.91", "1.1"),
        ("Kay", "7.5", "1", "1"),
        ("Lee", "8.5", "1", "1"),
    )
    track(clean_engine)

    lines = list(moves.describe(flags(clean_engine), ET))

    assert lines[0].startswith("FLAGGED LEGS: 3.")
    assert "(green): 2. Away from it (red): 0. No move (flat): 1." in lines[1]
    assert lines[2] == "  Of the 2 it moved on, 100% were green and 0% red."
    assert "  All: 3 flagged, 1 won, 1 lost: 50% won. Not graded yet: 1." in lines
    assert "  Green: 2 flagged, 1 won, 1 lost: 50% won. Not graded yet: 0." in lines
    assert "  Red: 0 flagged, 0 won, 0 lost: none decided yet. Not graded yet: 0." in lines
    assert "  Flat: 1 flagged, 0 won, 0 lost: none decided yet. Not graded yet: 1." in lines
    assert lines[-3] == (
        "  FLAT: Lee OVER 8.5 points (Wizards at Celtics, Sat 7:10 PM). Flagged Dec 19 6:12 PM: "
        "FanDuel +6.6%. The app did not move. Result: pending."
    )
    assert lines[-2] == (
        "  GREEN: Kay UNDER 8.5 points (Wizards at Celtics, Sat 7:10 PM). Flagged Dec 19 6:11 PM: "
        "Pinnacle +6.6%. The app moved the line from 8.5 to 7.5 at 6:20 PM. Result: lost."
    )
    assert lines[-1] == (
        "  GREEN: Jay OVER 8.5 points (Wizards at Celtics, Sat 7:10 PM). Flagged Dec 19 6:10 PM: "
        "Pinnacle +6.6%. The app changed that side's payout from 1.06x to 0.91x at 6:20 PM. Result: won."
    )


def test_an_empty_report():
    assert list(moves.describe([], ET)) == ["No leg has been flagged yet."]
