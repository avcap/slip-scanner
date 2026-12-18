"""The slip checker: from the sites' answers to the legs, the check of a slip and the graded record."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from slip_scanner import cli
from slip_scanner.collector.board import AppLine
from slip_scanner.collector.provider import PropQuote, ScheduledGame
from slip_scanner.comparison.compare import AppPrice, BookPrice, Game, compare
from slip_scanner.db.models import Slip, SlipLeg
from slip_scanner.payouts import AppPayouts, Entry
from slip_scanner.practice.espn import GameResult, GameState, PlayerResult
from slip_scanner.slips import Rules, best_slips, check_leg, check_slip, pick_for, stake_limit

CONFIG_FILE = Path(__file__).parents[1] / "config" / "collector.yaml"
TEAMS = ("Boston Celtics", "Washington Wizards")
TIP = datetime(2026, 12, 17, 0, 10, tzinfo=UTC)
BEFORE, AFTER = TIP - timedelta(minutes=30), TIP + timedelta(hours=8)
RULES = Rules(0.03, timedelta(minutes=5), 0.25, 0.02, "pinnacle")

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


@pytest.fixture
def run(clean_engine, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", clean_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ODDS_API_KEY", "")
    monkeypatch.setattr(cli, "STATE_FOLDER", tmp_path)
    monkeypatch.setattr(cli, "READ_EVERY_SECONDS", 0)

    def run(command, *options, now=BEFORE, quotes=(*GOOD, *FLIP), lines=LINES, box=(), updated_at=None):
        pinnacle = Site("pinnacle", quotes=quotes, updated_at=updated_at)
        monkeypatch.setitem(cli.PROVIDERS, "pinnacle", lambda settings, sport: pinnacle)
        for key in ("fanduel", "the_odds_api"):
            monkeypatch.setitem(
                cli.PROVIDERS, key, lambda settings, sport: pytest.fail("read a book it should not")
            )
        monkeypatch.setattr(
            cli, "APPS", {key: lambda sport, key=key: Site(key, lines=lines) for key in cli.APPS}
        )
        monkeypatch.setattr(cli, "Espn", lambda sport: Site("espn", box=box))
        monkeypatch.setattr(cli, "utc_now", lambda: now)
        return CliRunner().invoke(cli.app, [command, *options, "--config", str(CONFIG_FILE)])

    return run


def check(run, *options, **site):
    listed = run("slip", **site)
    assert listed.exit_code == 0, listed.output
    return run("slip", "--legs", "1,2", *options, **site)


def test_from_the_list_to_the_graded_record(run, clean_engine):
    listed = run("slip")
    assert listed.exit_code == 0, listed.output
    assert "LEGS THAT PASS THE RULES on Underdog: 2." in listed.output
    assert "  1. Baylor Scheierman OVER 9.5 points: +7." in listed.output
    assert "  2. Jaylen Brown OVER 6.5 rebounds: +7." in listed.output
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
    assert "      HIT  Baylor Scheierman OVER 9.5 points (12)" in record.output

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
        (("--payout", "3.5"), {"updated_at": BEFORE - timedelta(minutes=9)}, "the price is 9 min old"),
    ],
)
def test_a_slip_that_breaks_a_rule_is_refused(run, options, site, problem):
    result = check(run, "--balance", "130", *options, **site)
    assert result.exit_code == 1
    assert "REFUSED. Do not place this slip:" in result.output
    assert problem in result.output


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
    assert "Pinnacle has no prices for the Underdog lines in the next 24 hours." in result.output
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


def leg(player, over, under, *, multipliers=(1, 1), stat="player_points", now=BEFORE):
    fair = BookPrice(
        1, now, now, now, "pinnacle", "pinnacle", "Pinnacle", GAME, player, stat, Decimal("9.5"), over, under
    )
    app = AppPrice(
        1,
        "underdog",
        GAME,
        player,
        "points",
        Decimal("9.5"),
        *(Decimal(m) if m else None for m in multipliers),
    )
    [item] = compare([fair], [app], sport="basketball_nba", fair_book="pinnacle", timezone=UTC).app_chances
    return item


def test_a_side_the_app_does_not_offer_is_not_a_leg():
    item = leg("Jaylen Brown", -150, 125, multipliers=(None, "1.1"))
    assert check_leg(pick_for(item, "over", UNDERDOG), BEFORE, RULES).faults == (
        "the app does not offer this side",
    )


def test_the_best_slips_never_have_the_same_player_twice():
    legs = [
        check_leg(pick_for(leg(name, -150, 125), "over", UNDERDOG), BEFORE, RULES)
        for name in ("Jaylen Brown", "Jaylen Brown", "Baylor Scheierman")
    ]
    assert [[item.pick.item.line.player for item in slip.legs] for slip in best_slips(legs, UNDERDOG)] == [
        ["Jaylen Brown", "Baylor Scheierman"],
        ["Jaylen Brown", "Baylor Scheierman"],
    ]


@pytest.mark.parametrize(
    ("chance", "payout", "limit"),
    [
        (0.5, 3.5, Decimal("2.60")),  # Kelly is 30%, a quarter is 7.5%: the 2% cap.
        (0.3, 3.5, Decimal("0.65")),  # Kelly is 2%, a quarter is 0.5%.
        (0.25, 3.5, Decimal("0")),  # No edge.
    ],
)
def test_stake_limit(chance, payout, limit):
    assert stake_limit(chance, payout, Decimal("130"), RULES) == limit


def test_an_empty_slip_is_refused():
    assert check_slip([], payout=3.5, balance=Decimal("130"), stake=None, rules=RULES).problems == (
        "a slip needs at least 2 legs",
        "the slip is worth -100.0% at 3.5x, below the 3% minimum",
    )
