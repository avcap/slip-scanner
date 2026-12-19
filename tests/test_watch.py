"""Watching the apps, with made-up sites and a clock that only moves when the watcher waits or reads it."""

import re
from datetime import timedelta
from decimal import Decimal
from itertools import pairwise

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from test_comparison_run import CONFIG, MORNING, PAYOUTS, TEAMS, TIP, Book, points, sources

from slip_scanner.collector.board import AppLine
from slip_scanner.collector.provider import ProviderError, ScheduledGame
from slip_scanner.db.models import BoardLine, PracticePick
from slip_scanner.watch import Watcher, WatchStopped

FAIR = [points(114, -144)]  # Under 9.5: 55.8%.
LEVEL = [points(-110, -110)]
PLAYER = "Baylor Scheierman"


def line(number="9.5", over="1", under="1", *, stat="points", player=PLAYER):
    game = ScheduledGame("a1", *TEAMS, TIP)
    return AppLine(game, player, stat, Decimal(number), Decimal(over), Decimal(under))


class App:
    """Shows one board per reading. The last one stays up."""

    sport = "basketball_nba"

    def __init__(self, key, *boards):
        self.key, self.boards, self.read_at = key, list(boards), []
        self.clock = None

    def lines(self):
        self.read_at.append(self.clock.now)
        board = self.boards.pop(0) if len(self.boards) > 1 else self.boards[0]
        if isinstance(board, Exception):
            raise board
        return board


class Clock:
    def __init__(self):
        self.now, self.waits = MORNING, []

    def __call__(self):
        self.now += timedelta(milliseconds=1)
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += timedelta(seconds=seconds)


def watch(engine, books, apps, *, seconds, payouts=PAYOUTS):
    clock, said = Clock(), []
    for app in apps:
        app.clock = clock
    watcher = Watcher(
        engine, sources(*books), apps, CONFIG, payouts, say=said.append, clock=clock, sleep=clock.sleep
    )
    try:
        watcher.run(MORNING + timedelta(seconds=seconds))
    finally:
        watch.said = [re.sub(r"^10:\d\d:\d\d AM  ", "", message) for message in said]
    return watch.said


def flat(price=-115):
    return Book("fanduel", [points(price, price)])


def test_how_often_each_site_is_read(clean_engine):
    pinnacle, fanduel = Book("pinnacle", LEVEL), flat()
    underdog, prizepicks = App("underdog", [line()]), App("prizepicks", [line()])
    assert watch(clean_engine, [pinnacle, fanduel], [underdog, prizepicks], seconds=290) == []
    assert len(underdog.read_at) == 10
    assert all(29 < (b - a).total_seconds() < 31 for a, b in pairwise(underdog.read_at))
    assert (len(prizepicks.read_at), len(pinnacle.calls), len(fanduel.calls)) == (3, 3, 3)
    with Session(clean_engine) as session:
        assert session.scalar(select(func.count()).select_from(BoardLine)) == 2  # Nothing changed.


def test_many_games_leave_the_fast_apps_their_turns(clean_engine):
    """A full Sunday takes longer to read than the two minutes between two full reads."""
    pinnacle, underdog = Book("pinnacle", LEVEL), App("underdog", [line()])
    prizepicks = App("prizepicks", [line()])
    read = pinnacle.props

    def slowly(*args):
        underdog.clock.now += timedelta(seconds=130)
        return read(*args)

    pinnacle.props = slowly
    watch(clean_engine, [pinnacle], [underdog, prizepicks], seconds=600)
    fast, full = (
        [round((moment - MORNING).total_seconds()) for moment in app.read_at]
        for app in (underdog, prizepicks)
    )
    assert full == [130, 350, 570]
    assert fast == [130, 160, 190, 350, 380, 410, 570]


def test_a_moved_line_is_said_with_the_fair_line(clean_engine):
    underdog = App(
        "underdog",
        [line("9.5"), line("5.5", stat="rebounds"), line("3.5", stat="double_doubles")],
        [line("10.5"), line("6.5", stat="rebounds"), line("4.5", stat="double_doubles")],
        [line("9.5"), line("6.5", stat="rebounds"), line("4.5", stat="double_doubles")],
    )
    assert sorted(watch(clean_engine, [Book("pinnacle", LEVEL)], [underdog], seconds=80)) == [
        "MOVED     Underdog: Baylor Scheierman points 10.5 -> 9.5 (Pinnacle has 9.5 too)",
        "MOVED     Underdog: Baylor Scheierman points 9.5 -> 10.5 (Pinnacle has 9.5)",
        "MOVED     Underdog: Baylor Scheierman rebounds 5.5 -> 6.5 (no Pinnacle price)",
    ]


def test_the_fair_line_of_a_move_is_never_from_another_bet(clean_engine):
    """FanDuel's 12.5 against Pinnacle's 9.5 says nothing about the rebounds that moved."""
    books = [Book("pinnacle", LEVEL), Book("fanduel", [points(-115, -115, line="12.5")])]
    rebounds = [[line(number, stat="rebounds")] for number in ("5.5", "6.5")]
    assert watch(clean_engine, books, [App("underdog", *rebounds)], seconds=50) == [
        "MOVED     Underdog: Baylor Scheierman rebounds 5.5 -> 6.5 (no Pinnacle price)"
    ]


def test_a_pick_is_announced_once_after_a_second_look_and_again_when_it_is_gone(clean_engine):
    pinnacle = Book("pinnacle", FAIR)
    good, bad = [line()], [line("9.5", "1.2", "0.8")]
    underdog = App("underdog", good, good, good, good, bad)
    said = watch(clean_engine, [pinnacle], [underdog], seconds=110)
    assert len(said) == 2
    assert said[0].startswith("UNCHECKED Underdog: +4.4%   55.8%   53.5%  Baylor Scheierman UNDER 9.5 points")
    assert said[0].endswith("Pinnacle's price 0 min old [only if its payouts are right]")
    assert said[1].startswith("GONE      Underdog: +4.4%")
    assert len(pinnacle.calls) == 2  # The second one is the second look.
    assert len(underdog.read_at) == 5


def test_an_announced_pick_is_in_the_practice_log_even_if_it_is_gone_by_the_next_full_read(clean_engine):
    underdog = App("underdog", [line("8.5")], [line()], [line()], [line("8.5")])
    said = watch(clean_engine, [Book("pinnacle", FAIR)], [underdog], seconds=80)
    assert [message.split()[0] for message in said] == ["MOVED", "UNCHECKED", "MOVED", "GONE"]
    with Session(clean_engine) as session:
        [pick] = session.scalars(select(PracticePick)).all()
        assert (pick.side, session.get(BoardLine, pick.board_line_id).line) == ("under", Decimal("9.5"))


@pytest.mark.parametrize("changed", ["fair price", "app"])
def test_a_pick_that_fails_the_second_look_is_not_announced(clean_engine, changed):
    pinnacle = Book("pinnacle", FAIR, LEVEL if changed == "fair price" else FAIR)
    underdog = App("underdog", [line()], [line() if changed == "fair price" else line("8.5")])
    said = watch(clean_engine, [pinnacle], [underdog], seconds=20)
    assert not [message for message in said if "MOVED" not in message and "could not" not in message]


def test_only_checked_payouts_are_called_worth_it(clean_engine):
    payouts = {"underdog": PAYOUTS["underdog"].model_copy(update={"verified": True})}
    [said] = watch(
        clean_engine, [Book("pinnacle", FAIR)], [App("underdog", [line()])], seconds=20, payouts=payouts
    )
    assert said.startswith("WORTH IT  Underdog: +4.4%") and said.endswith("Pinnacle's price 0 min old")


def test_a_pick_by_its_own_payout(clean_engine):
    sleeper = App("sleeper", [line(over="1.7", under="1.9")])
    [said] = watch(clean_engine, [Book("pinnacle", FAIR)], [sleeper], seconds=20)
    # 55.8% x 1.9.
    assert said.startswith(
        "UNCHECKED Sleeper: +6.0%   55.8%   52.6%  Baylor Scheierman UNDER 9.5 points, pays 1.9x"
    )


def test_a_book_bet_is_announced_once(clean_engine):
    books = [Book("pinnacle", FAIR), flat(-113)]
    said = watch(clean_engine, books, [App("underdog", [line("8.5")])], seconds=290)
    assert len(said) == 1
    assert said[0].startswith("WORTH IT  FanDuel: Baylor Scheierman UNDER 9.5 points at -113, edge +5.2%")


def test_a_failing_app_is_left_alone_after_three_times(clean_engine):
    refused = ProviderError("HTTP 403", fatal=True)
    underdog = App("underdog", refused)
    sleeper = App("sleeper", [line("9.5")], refused, refused, [line("9.5")])
    said = watch(clean_engine, [Book("pinnacle", LEVEL)], [underdog, sleeper], seconds=290)
    assert said == [
        "Underdog could not be read: HTTP 403",
        "Sleeper could not be read: HTTP 403",
        "Underdog failed 3 times in a row, so it is left alone now",
    ]
    assert (len(underdog.read_at), len(sleeper.read_at)) == (3, 10)


def test_failures_only_count_when_they_are_in_a_row(clean_engine):
    refused, good = ProviderError("HTTP 502"), [line()]
    underdog = App("underdog", refused, refused, good, refused, refused, good)
    said = watch(clean_engine, [Book("pinnacle", LEVEL)], [underdog], seconds=290)
    assert said == ["Underdog could not be read: HTTP 502"] * 2
    assert len(underdog.read_at) == 10


def test_lines_of_an_app_that_failed_are_not_compared(clean_engine):
    """The last board could be minutes old by the time the fair price changes."""
    pinnacle = Book("pinnacle", LEVEL, FAIR)
    underdog = App("underdog", [line()], ProviderError("HTTP 502"))
    said = watch(clean_engine, [pinnacle], [underdog], seconds=130)
    assert not [message for message in said if message.startswith(("WORTH IT", "UNCHECKED"))]


def test_it_stops_without_a_fair_price(clean_engine):
    pinnacle = Book("pinnacle", LEVEL)
    pinnacle.games = lambda start, end: (_ for _ in ()).throw(ProviderError("HTTP 403", fatal=True))
    with pytest.raises(WatchStopped, match="Pinnacle sets the fair price"):
        watch(clean_engine, [pinnacle], [App("underdog", [line()])], seconds=600)
    assert watch.said[-1] == "Pinnacle failed 3 times in a row, so it is left alone now"
