"""The slip checker: from the sites' answers to the legs, the check of a slip and the graded record."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from slip_scanner import cli
from slip_scanner.collector.board import AppLine
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame
from slip_scanner.comparison.compare import AppPrice, BookPrice, Game, compare
from slip_scanner.db.models import PracticePick, PropSnapshot, Slip, SlipLeg, Sportsbook
from slip_scanner.payouts import AppPayouts, Entry
from slip_scanner.practice.espn import GameResult, GameState, PlayerResult
from slip_scanner.practice.grade import fair_price
from slip_scanner.slips import Rules, Strategy, best_slips, check_leg, check_slip, pick_for, stake_limit

CONFIG_FILE = Path(__file__).parent / "config" / "collector.yaml"
TEAMS = ("Boston Celtics", "Washington Wizards")
TIP = datetime(2026, 12, 17, 0, 10, tzinfo=UTC)
BEFORE, AFTER = TIP - timedelta(minutes=30), TIP + timedelta(hours=8)
RULES = Rules(0.03, timedelta(minutes=5), 0.25, 0.02, Decimal("5"), ("pinnacle", "fanduel"))

# Each over is worth about +7% at Underdog's 1x, against the 2-pick's 53.45%. Brown's line is a coin flip.
GOOD = [
    ("player_points", "Baylor Scheierman", "9.5", -150, 125),
    ("player_rebounds", "Jaylen Brown", "6.5", -150, 125),
]
FLIP = [("player_points", "Jaylen Brown", "24.5", -110, -110)]
LINES = [
    ("Baylor Scheierman", "points", "9.5", 1, 1),
    ("Jaylen Brown", "rebounds", "6.5", 1, 1),
    ("Jaylen Brown", "points", "24.5", 1, 1),
]


class Site:
    """Stands in for Pinnacle, Underdog and ESPN."""

    sport, usage = "basketball_nba", None

    def __init__(self, key, *, quotes=(), lines=(), box=(), updated_at=None):
        self.key, self.quotes, self.app_lines, self.box = key, quotes, lines, box
        self.updated_at = updated_at

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def props_cost(self, markets, books):
        return 0

    def props(self, game_id, markets, books):
        return [
            PropQuote(self.key, self.key, market, player, Decimal(line), over, under, self.updated_at)
            for market, player, line, over, under in self.quotes
            if market in markets
        ]

    def lines(self):
        game = ScheduledGame("a1", *TEAMS, TIP)
        return [
            AppLine(game, player, stat, Decimal(line), Decimal(over), Decimal(under))
            for player, stat, line, over, under in self.app_lines
        ]

    def games(self, start, end=None):
        if end is None:
            return [GameResult("e1", *TEAMS, TIP, GameState.FINAL, ("2", "27"))]
        return [ScheduledGame(f"{self.key}-1", *TEAMS, TIP)]

    def players(self, game):
        return [PlayerResult(name, bool(stats), stats) for name, stats in self.box]

    def rosters(self, game):
        return []


class TimedSite(Site):
    """Pinnacle: it says when the next copy of a game's prices comes."""

    def next_price_in(self, game_id):
        return timedelta(minutes=15)


@pytest.fixture
def run(clean_engine, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", clean_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ODDS_API_KEY", "")
    monkeypatch.setattr(cli, "STATE_FOLDER", tmp_path)
    monkeypatch.setattr(cli, "READ_EVERY_SECONDS", 0)
    slept = []
    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=slept.append))

    def run(
        command,
        *options,
        now=BEFORE,
        quotes=(*GOOD, *FLIP),
        fanduel=(),
        lines=LINES,
        box=(),
        updated_at=None,
        ticking=False,
    ):
        """`updated_at` is the time of Pinnacle's prices. FanDuel's are as old as the read.

        `ticking` moves the clock on by every wait.
        """
        books = {
            "pinnacle": TimedSite("pinnacle", quotes=quotes, updated_at=updated_at),
            "fanduel": Site("fanduel", quotes=fanduel),
        }
        for key, book in books.items():
            monkeypatch.setitem(cli.PROVIDERS, key, lambda settings, sport, book=book: book)
        monkeypatch.setitem(
            cli.PROVIDERS, "the_odds_api", lambda settings, sport: pytest.fail("read a source that charges")
        )
        monkeypatch.setattr(
            cli, "APPS", {key: lambda sport, key=key: Site(key, lines=lines) for key in cli.APPS}
        )
        monkeypatch.setattr(cli, "Espn", lambda sport: Site("espn", box=box))
        start = len(slept)
        waited = (lambda: timedelta(seconds=sum(slept[start:]))) if ticking else timedelta
        monkeypatch.setattr(cli, "utc_now", lambda: now + waited())
        files = ["--config", str(CONFIG_FILE)]
        if command in ("slip", "synced"):
            files += ["--strategy", str(CONFIG_FILE.parent / "strategy.yaml")]
        return CliRunner().invoke(cli.app, [command, *options, *files])

    run.slept = slept
    return run


def check(run, *options, **site):
    listed = run("slip", **site)
    assert listed.exit_code == 0, listed.output
    return run("slip", "--legs", "1,2", *options, **site)


def test_from_the_list_to_the_graded_record(run, clean_engine):
    listed = run("slip")
    assert listed.exit_code == 0, listed.output
    assert "LEGS THAT PASS THE RULES on Underdog: 2." in listed.output
    assert "  1. Baylor Scheierman OVER 9.5 points: passed by Pinnacle. Pinnacle +7." in listed.output
    assert "  2. Jaylen Brown OVER 6.5 rebounds: passed by Pinnacle. Pinnacle +7." in listed.output
    assert "Jaylen Brown OVER 24.5" not in listed.output and "UNDER 24.5" not in listed.output
    assert "2-pick Standard: legs 1 + 2, about 3.50x" in listed.output
    assert "slip-scanner slip --legs 1,2 --payout <payout shown>" in listed.output

    placed = run(
        "slip", "--legs", "1,2", "--payout", "3.5", "--balance", "130", "--stake", "1.5", "--placed",
        "--funds", "cash",
    )  # fmt: skip
    assert placed.exit_code == 0, placed.output
    assert "OK TO PLACE: worth +15.5% at 3.5x, chance 33.0%." in placed.output
    assert "Most to stake: $2.01" in placed.output
    assert "Saved as placed slip" in placed.output

    box = [
        ("Baylor Scheierman", {"player_points": 12}),
        ("Jaylen Brown", {"player_points": 30, "player_rebounds": 8}),
    ]
    graded = run("grade", now=AFTER, box=box)
    assert graded.exit_code == 0, graded.output
    assert "Settled 1 placed slips" in graded.output
    record = run("my-slips")
    assert record.exit_code == 0, record.output
    assert "PLACED SLIPS: 1, 1 settled: 1 won, 0 lost, $1.50 staked, $+3.75" in record.output
    assert "$1.50, cash at 3.5x, passed the rules. WON $+3.75" in record.output
    assert "      HIT  Baylor Scheierman OVER 9.5 points (12), passed by Pinnacle" in record.output
    assert "  legs Pinnacle passed: 2, 2 hit, 0 missed, 100% hit" in record.output
    assert "FanDuel" not in record.output

    with Session(clean_engine) as session:
        slip = session.scalars(select(Slip)).one()
        assert (slip.status, slip.payout_amount, slip.rules_passed) == ("settled", Decimal("5.25"), True)
        assert [leg.result for leg in session.scalars(select(SlipLeg).order_by(SlipLeg.leg_no))] == [
            "hit"
        ] * 2


@pytest.mark.parametrize(
    ("brown", "outcome"),
    [
        ({"player_points": 30, "player_rebounds": 3}, "LOST $-1.00"),
        ({}, "CHECK THE APP: a push or void"),  # He did not play.
        (None, "open"),  # In neither the box score nor the rosters.
    ],
)
def test_a_missed_leg_loses_and_a_void_waits_for_a_look(run, brown, outcome):
    placed = check(run, "--payout", "3.5", "--balance", "130", "--stake", "1", "--placed")
    assert placed.exit_code == 0, placed.output
    box = [
        ("Baylor Scheierman", {"player_points": 12}),
        *([("Jaylen Brown", brown)] if brown is not None else []),
    ]
    assert run("grade", now=AFTER, box=box).exit_code == 0
    assert outcome in run("my-slips").output


@pytest.mark.parametrize(
    ("options", "site", "problem"),
    [
        (("--payout", "2.5"), {}, "the slip is worth -"),
        (("--payout", "3.5", "--stake", "5"), {}, "a $5.00 stake is over the $2.01 limit"),
        (
            ("--payout", "3.5"),
            {"updated_at": BEFORE - timedelta(minutes=9)},
            "Pinnacle: worth +7.5%, but its price is 9 min old, over the 5 min limit",
        ),
    ],
)
def test_a_slip_that_breaks_a_rule_is_refused(run, options, site, problem):
    result = check(run, "--balance", "130", *options, **site)
    assert result.exit_code == 1
    assert "REFUSED. Do not place this slip:" in result.output
    assert problem in result.output, result.output


def test_a_leg_that_moved_is_refused(run):
    assert run("slip").exit_code == 0
    moved = [("Baylor Scheierman", "points", "10.5", 1, 1), *LINES[1:]]
    result = run("slip", "--legs", "1,2", "--payout", "3.5", "--balance", "130", lines=moved)
    assert result.exit_code == 1
    assert "Baylor Scheierman OVER 9.5 points: not on the app at that line now" in result.output


def test_a_refused_slip_can_still_be_saved_as_placed(run, clean_engine):
    result = check(run, "--payout", "2.5", "--balance", "130", "--stake", "10", "--placed")
    assert result.exit_code == 1
    assert "Saved as placed slip" in result.output
    assert "BROKE THE RULES" in run("my-slips").output
    with Session(clean_engine) as session:
        slip = session.scalars(select(Slip)).one()
        assert slip.rules_passed is False
        assert "stake is over" in (slip.rule_problems or "")


def test_no_bet_when_fewer_than_two_legs_pass(run):
    result = run("slip", quotes=(GOOD[0], *FLIP))
    assert result.exit_code == 0, result.output
    assert "NO BET: fewer than 2 legs pass." in result.output
    assert "has no prices" not in result.output


def test_no_bet_when_pinnacle_has_no_prices_yet(run):
    result = run("slip", quotes=())
    assert result.exit_code == 0, result.output
    assert "Pinnacle or FanDuel has no prices for the Underdog lines in the next 24 hours." in result.output
    assert "NO BET" in result.output


def test_wait_reads_again_until_the_price_is_fresh(run, monkeypatch):
    assert run("slip").exit_code == 0
    ages = iter([timedelta(minutes=9), timedelta(0)])
    original = Site.props

    def props(self, game_id, markets, books):
        self.updated_at = BEFORE - next(ages, timedelta(0))
        return original(self, game_id, markets, books)

    monkeypatch.setattr(Site, "props", props)
    result = run("slip", "--legs", "1,2", "--payout", "3.5", "--balance", "130", "--wait")
    assert result.exit_code == 0, result.output
    assert "Reading again in 2 minutes" in result.output
    assert "OK TO PLACE" in result.output


def test_checking_needs_a_list_first(run):
    result = run("slip", "--legs", "1,2", "--payout", "3.5", "--balance", "130")
    assert result.exit_code == 2
    assert "no list of legs yet" in result.output


GAME = Game(*TEAMS, TIP)
UNDERDOG = AppPayouts(
    verified=False, source="test", entries=(Entry(name="2-pick Standard", picks=2, pays={2: 3.5}),)
)


def leg(player, over, under, *, multipliers=(1, 1), stat="player_points", now=BEFORE, book="pinnacle"):
    fair = BookPrice(1, now, now, now, book, book, book, GAME, player, stat, Decimal("9.5"), over, under)
    app = AppPrice(
        1,
        "underdog",
        GAME,
        player,
        "points",
        Decimal("9.5"),
        *(Decimal(m) if m else None for m in multipliers),
    )
    [item] = compare([fair], [app], sport="basketball_nba", fair_book=book, timezone=UTC).app_chances
    return item


def test_a_side_the_app_does_not_offer_is_not_a_leg():
    item = leg("Jaylen Brown", -150, 125, multipliers=(None, "1.1"))
    checked = check_leg({"pinnacle": pick_for(item, "over", UNDERDOG)}, BEFORE, RULES)
    assert not checked.worth_it
    assert checked.problems == ("no fair book passes it. Pinnacle: the app does not offer this side",)


def test_the_best_slips_never_have_the_same_player_twice():
    legs = [
        check_leg({"pinnacle": pick_for(leg(name, -150, 125), "over", UNDERDOG)}, BEFORE, RULES)
        for name in ("Jaylen Brown", "Jaylen Brown", "Baylor Scheierman")
    ]
    assert [[item.pick.item.line.player for item in slip.legs] for slip in best_slips(legs, UNDERDOG)] == [
        ["Jaylen Brown", "Baylor Scheierman"],
        ["Jaylen Brown", "Baylor Scheierman"],
    ]


@pytest.mark.parametrize(
    ("chance", "payout", "balance", "limit"),
    [
        (0.5, 3.5, "130", Decimal("2.60")),  # Kelly is 30%, a quarter is 7.5%: the 2% cap.
        (0.3, 3.5, "130", Decimal("0.65")),  # Kelly is 2%, a quarter is 0.5%.
        (0.25, 3.5, "130", Decimal("0")),  # No edge.
        (0.5, 3.5, "1000", Decimal("5.00")),  # 2% is $20: the $5 cap.
    ],
)
def test_stake_limit(chance, payout, balance, limit):
    assert stake_limit(chance, payout, Decimal(balance), RULES) == limit


def test_an_empty_slip_is_refused():
    assert check_slip([], payout=3.5, balance=Decimal("130"), stake=None, rules=RULES).problems == (
        "a slip needs at least 2 legs",
        "the slip is worth -100.0% at 3.5x, below the 3% minimum",
    )


# The fair books. The same two overs at FanDuel: -150/125 is worth about +7%, -140/115 about +4%.
FANDUEL_GOOD = [(market, player, line, -140, 115) for market, player, line, _, _ in GOOD]
STALE = {"updated_at": BEFORE - timedelta(minutes=9)}
SLIP = ("--payout", "3.5", "--balance", "130")


def test_a_fresh_fanduel_price_passes_a_leg_when_pinnacles_is_too_old(run, clean_engine):
    listed = run("slip", fanduel=FANDUEL_GOOD, **STALE)
    assert (
        "  1. Baylor Scheierman OVER 9.5 points: passed by FanDuel. "
        "Pinnacle +7.5% (chance 57.4%, 9 min old, too old to count); FanDuel +4.1% (chance 55.6%, 0 min old)"
    ) in listed.output
    placed = run("slip", "--legs", "1,2", *SLIP, "--stake", "1", "--placed", fanduel=FANDUEL_GOOD, **STALE)
    assert placed.exit_code == 0, placed.output
    # The slip's chance is FanDuel's, the book that passed the legs: 55.6% twice.
    assert "OK TO PLACE: worth +8.3% at 3.5x, chance 31.0%." in placed.output
    assert "  Leg 1: Baylor Scheierman OVER 9.5 points: passed by FanDuel. Pinnacle +7.5%" in placed.output
    # Each rating keeps when its book made the price: Pinnacle's own stamp, and FanDuel's read.
    with Session(clean_engine) as session:
        priced = session.execute(
            select(Sportsbook.key, PracticePick.fair_priced_at)
            .join(PropSnapshot, fair_price())
            .join(Sportsbook, Sportsbook.id == PropSnapshot.sportsbook_id)
            .distinct()
        ).all()
    assert sorted(priced) == [("fanduel", BEFORE), ("pinnacle", BEFORE - timedelta(minutes=9))]
    box = [
        ("Baylor Scheierman", {"player_points": 12}),
        ("Jaylen Brown", {"player_points": 30, "player_rebounds": 3}),
    ]
    assert run("grade", now=AFTER, box=box).exit_code == 0
    record = run("my-slips").output
    assert "      HIT  Baylor Scheierman OVER 9.5 points (12), passed by FanDuel" in record
    assert "     MISS  Jaylen Brown OVER 6.5 rebounds (3), passed by FanDuel" in record
    assert "  legs FanDuel passed: 2, 1 hit, 1 missed, 50% hit" in record
    assert "legs Pinnacle passed" not in record
    # Both books' ratings of both legs are in the practice log, graded, each under its own book.
    results = run("practice").output
    assert "By Pinnacle's fair price:" in results and "By FanDuel's fair price:" in results


def test_a_leg_both_books_pass_says_both_and_counts_at_the_lower_chance(run):
    listed = run("slip", fanduel=FANDUEL_GOOD)
    assert "  1. Baylor Scheierman OVER 9.5 points: passed by Pinnacle and FanDuel. " in listed.output
    result = run("slip", "--legs", "1,2", *SLIP, fanduel=FANDUEL_GOOD)
    assert "OK TO PLACE: worth +8.3% at 3.5x, chance 31.0%." in result.output


def test_one_book_is_enough_when_the_other_says_no(run):
    against = [(market, player, line, -110, -110) for market, player, line, _, _ in GOOD]
    result = check(run, *SLIP, fanduel=against)
    assert result.exit_code == 0, result.output
    assert "passed by Pinnacle. Pinnacle +7.5% (chance 57.4%, 0 min old); FanDuel -6.5%" in result.output
    assert "OK TO PLACE: worth +15.5% at 3.5x, chance 33.0%." in result.output


def test_a_line_only_fanduel_prices_can_be_a_leg(run):
    result = check(run, *SLIP, quotes=FLIP, fanduel=FANDUEL_GOOD)
    assert result.exit_code == 0, result.output
    assert "Leg 1: Baylor Scheierman OVER 9.5 points: passed by FanDuel. FanDuel +4.1%" in result.output
    assert "Pinnacle" not in result.output.split("Leg 1:")[1].split("\n")[0]


def test_a_leg_is_refused_when_the_only_book_that_likes_it_is_too_old(run):
    against = [(market, player, line, -110, -110) for market, player, line, _, _ in GOOD]
    result = check(run, *SLIP, fanduel=against, **STALE)
    assert result.exit_code == 1
    assert "REFUSED. Do not place this slip:" in result.output
    assert (
        "no fair book passes it. Pinnacle: worth +7.5%, but its price is 9 min old, over the 5 min limit; "
        "FanDuel: worth -6.5%, below the 3% minimum"
    ) in result.output
    assert "NOT PASSED NOW, every price that likes it is too old" in result.output


def test_a_book_passes_a_leg_only_with_a_fresh_price_worth_the_minimum():
    old = BEFORE - timedelta(minutes=6)
    picks = {
        "pinnacle": pick_for(leg("Jaylen Brown", -150, 125, now=old), "over", UNDERDOG),
        "fanduel": pick_for(leg("Jaylen Brown", -140, 115, book="fanduel"), "over", UNDERDOG),
    }
    both = check_leg(picks, BEFORE, RULES)
    assert (both.passed_by, both.view.book, both.stale) == (("fanduel",), "fanduel", False)
    fresh = check_leg(
        {**picks, "pinnacle": pick_for(leg("Jaylen Brown", -150, 125), "over", UNDERDOG)}, BEFORE, RULES
    )
    # Both pass: the slip counts the leg at the lower of the two chances.
    assert (fresh.passed_by, fresh.view.book) == (("pinnacle", "fanduel"), "fanduel")
    alone = check_leg({"pinnacle": picks["pinnacle"]}, BEFORE, RULES)
    assert (alone.passed_by, alone.worth_it, alone.stale) == ((), True, True)
    with pytest.raises(ValueError, match="needs a fair book's price"):
        check_leg({}, BEFORE, RULES)


def test_keep_watching_lists_the_legs_at_every_scan_and_never_stops_early(run, monkeypatch):
    reads = iter([(GOOD[0], *FLIP), (GOOD[0], *FLIP)])
    original = Site.props

    def props(self, game_id, markets, books):
        if self.key == "pinnacle":
            self.quotes = next(reads, (*GOOD, *FLIP))
        return original(self, game_id, markets, books)

    monkeypatch.setattr(Site, "props", props)
    result = run("slip", "--keep-watching")
    assert result.exit_code == 0, result.output
    # Two legs pass from the third scan on, and the watch still runs all thirteen scans.
    assert run.slept == [300] * 12  # Five minutes, in seconds, before each later scan.
    assert result.output.count("LEGS THAT PASS THE RULES") == 13
    assert result.output.count("LEGS THAT PASS THE RULES on Underdog: 1.") == 2
    assert result.output.count("LEGS THAT PASS THE RULES on Underdog: 2.") == 11
    # Every list is under the time it was made.
    for scan in range(1, 14):
        assert re.search(rf"\n\d+:\d\d [AP]M  SCAN {scan} of 13\n", result.output)
    assert result.output.endswith("STOPPED WATCHING after 60 minutes.\n")
    # The numbers of the last list are the ones a slip is checked by.
    assert run("slip", "--legs", "1,2", *SLIP).exit_code == 0


def test_keep_watching_lists_every_scan_when_nothing_passes(run):
    result = run("slip", "--keep-watching", quotes=FLIP)
    assert "SCAN 13 of 13" in result.output
    assert result.output.count("LEGS THAT PASS THE RULES") == 13
    assert result.output.count("NO BET: fewer than 2 legs pass.") == 13
    assert result.output.endswith("STOPPED WATCHING after 60 minutes.\n")


def test_the_watch_is_an_hour_for_the_nba_and_ninety_minutes_for_the_nfl():
    strategy = Strategy.load(CONFIG_FILE.parent / "strategy.yaml")
    assert strategy.watch_minutes == {"basketball_nba": 60, "americanfootball_nfl": 90}
    assert strategy.watch_every_minutes == 5


def test_keep_watching_does_not_count_a_leg_whose_only_good_price_is_too_old(run):
    result = run("slip", "--keep-watching", **STALE)
    assert "SCAN 13 of 13" in result.output
    assert "NOT PASSED NOW" in result.output
    assert result.output.endswith("STOPPED WATCHING after 60 minutes.\n")


def test_keep_watching_does_not_check_a_slip(run):
    result = run("slip", "--keep-watching", "--legs", "1,2", *SLIP)
    # The message is in a box as wide as the terminal, and an option's name can be in colour.
    message = " ".join(result.output.replace("│", " ").split())
    assert (result.exit_code, "only lists legs" in message) == (2, True)


def test_synced_reads_fanduel_the_moment_pinnacle_puts_out_a_new_price(run, clean_engine):
    early = TIP - timedelta(hours=2)
    # The ordinary scan first: the in-sync ratings are kept even though the prices are the same.
    assert run("slip", now=early, fanduel=FANDUEL_GOOD).exit_code == 0
    result = run("synced", now=early, fanduel=FANDUEL_GOOD, ticking=True)
    assert result.exit_code == 0, result.output
    assert "Reading in sync with Pinnacle for 60 minutes, until " in result.output
    # A new price every 15 minutes, read 10 seconds after it is due: 3 of them fit in the hour.
    assert run.slept == [910, 910, 910]
    assert result.output.count("Washington Wizards at Boston Celtics: Pinnacle price made ") == 3
    assert result.output.count("; FanDuel read ") == 3
    assert result.output.count("  Legs that pass now: 2") == 3
    assert "Baylor Scheierman OVER 9.5 points: passed by Pinnacle and FanDuel" in result.output
    assert result.output.endswith("STOPPED after 60 minutes: 3 reads in sync with Pinnacle.\n")
    with Session(clean_engine) as session:
        rows = session.execute(
            select(Sportsbook.key, PracticePick.series, PracticePick.fair_priced_at)
            .join(PropSnapshot, fair_price())
            .join(Sportsbook, Sportsbook.id == PropSnapshot.sportsbook_id)
        ).all()
    series = {(book, kind) for book, kind, _ in rows}
    assert series == {("pinnacle", "normal"), ("fanduel", "normal"), ("fanduel", "synced")}
    # FanDuel's in-sync ratings carry the time of the in-sync read, not of the ordinary scan before it.
    assert {at for book, kind, at in rows if kind == "synced"} == {early + timedelta(seconds=910)}
    # The numbered list of the ordinary scan is untouched, so a slip is still checked by its numbers.
    assert run("slip", "--legs", "1,2", *SLIP, now=early, fanduel=FANDUEL_GOOD).exit_code == 0
    box = [
        ("Baylor Scheierman", {"player_points": 12}),
        ("Jaylen Brown", {"player_points": 30, "player_rebounds": 3}),
    ]
    assert run("grade", now=AFTER, box=box).exit_code == 0
    report = run("practice").output
    assert "By FanDuel's fair price:" in report
    assert "By FanDuel's fair price, read the moment another book put out a new price:" in report


def test_synced_stops_when_no_game_is_left(run):
    result = run("synced", fanduel=FANDUEL_GOOD, ticking=True)
    assert result.exit_code == 0, result.output
    # The game starts 30 minutes after the first look: one read at 15 minutes, and none after tip-off.
    assert run.slept == [910]
    assert "Pinnacle has no new price coming before a game in the next 24 hours starts." in result.output


def test_synced_does_not_count_a_read_when_pinnacles_price_is_not_new(run, clean_engine, monkeypatch):
    early = TIP - timedelta(hours=2)
    refused = iter([True])
    original = Site.props

    def props(self, game_id, markets, books):
        if self.key == "pinnacle":
            # Refused once, right after the stored price ran out; after that an old price, then new ones.
            if next(refused, False):
                raise ProviderError("HTTP 401", fatal=True)
            self.updated_at = early if len(run.slept) < 3 else cli.utc_now()
        return original(self, game_id, markets, books)

    monkeypatch.setattr(Site, "props", props)
    result = run("synced", now=early, fanduel=FANDUEL_GOOD, ticking=True)
    assert result.exit_code == 0, result.output
    assert "Pinnacle had no new price yet (Washington Wizards at Boston Celtics: HTTP 401)" in result.output
    assert "Pinnacle had no new price yet (its price was made " in result.output
    assert result.output.count("Not counted as in sync.") == 2
    # After each miss it waits longer before looking again: at least 15 seconds, then 30.
    assert run.slept[:3] == [910, 910, 910]
    assert "reads in sync with Pinnacle." in result.output
    with Session(clean_engine) as session:
        rows = session.execute(
            select(PracticePick.series, PracticePick.fair_priced_at)
            .join(PropSnapshot, fair_price())
            .join(Sportsbook, Sportsbook.id == PropSnapshot.sportsbook_id)
            .where(Sportsbook.key == "fanduel")
        ).all()
    # FanDuel was only rated on the reads where Pinnacle's price was new.
    assert rows and {kind for kind, _ in rows} == {"synced"}
    assert min(at for _, at in rows) == early + timedelta(seconds=2730)
