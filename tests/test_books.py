"""Every book's number side by side. The shown-only books are read on request and never pass a leg."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text
from typer.testing import CliRunner

from slip_scanner import books, cli
from slip_scanner.collector.board import AppLine
from slip_scanner.collector.provider import PropQuote, ScheduledGame, Usage
from slip_scanner.comparison.compare import AppPrice, BookPrice, Game, compare
from slip_scanner.payouts import load_payouts
from slip_scanner.practice import moves

ROOT = Path(__file__).parents[1]
TEAMS = ("Boston Celtics", "Washington Wizards")
TIP = datetime(2026, 12, 17, 0, 10, tzinfo=UTC)
NOW = TIP - timedelta(minutes=30)
GAME = Game(*TEAMS, TIP)
PAYOUTS = load_payouts(ROOT / "config" / "payouts.yaml")["underdog"]


def chance(book, over, under, *, player="Jay", line="9.5", multipliers=("1", "1"), row=1, age=0):
    at = NOW - timedelta(minutes=age)
    fair = BookPrice(
        1, at, at, at, book, book, book, GAME, player, "player_points", Decimal(line), over, under
    )
    over_pays, under_pays = (Decimal(m) if m else None for m in multipliers)
    app = AppPrice(row, "underdog", GAME, player, "points", Decimal(line), over_pays, under_pays)
    [item] = compare([fair], [app], sport="basketball_nba", fair_book=book, timezone=UTC).app_chances
    return item


def test_each_side_has_every_books_number_best_first():
    by_book = {
        "pinnacle": [chance("pinnacle", -110, -110)],
        "draftkings": [chance("draftkings", -150, 125, age=4)],
    }

    over, under = books.sides(by_book, PAYOUTS, NOW)

    assert (over.side, under.side) == ("over", "under")
    assert [edge.book for edge in over.edges] == ["pinnacle", "draftkings"]
    pinnacle, draftkings = over.edges
    assert pinnacle.edge == pytest.approx(0.5 / 0.5345 - 1, abs=1e-3)
    assert draftkings.edge > 0.05 and draftkings.minutes_old == 4
    assert over.best == draftkings.edge
    assert under.by(["draftkings", "fanduel", "pinnacle"]) == [under.edges[1], under.edges[0]]


def test_a_higher_multiplier_needs_less_and_a_side_the_app_does_not_offer_is_left_out():
    by_book = {"pinnacle": [chance("pinnacle", -110, -110, multipliers=("1.1", None))]}

    [over] = books.sides(by_book, PAYOUTS, NOW)

    assert (over.side, over.multiplier) == ("over", Decimal("1.1"))
    assert over.edges[0].edge == pytest.approx(0.5 * 1.1 / 0.5345 - 1, abs=1e-3)


def describe(by_book, **options):
    found = books.sides(by_book, PAYOUTS, NOW)
    settings = {"fair_books": ["pinnacle", "fanduel"], "shown_books": ["draftkings", "betmgm"], "top": 1}
    return list(books.describe(found, minimum=0.03, app="underdog", timezone=UTC, **{**settings, **options}))


def test_the_report_names_every_book_and_says_which_can_pass():
    by_book = {
        "pinnacle": [chance("pinnacle", -110, -110)],
        "draftkings": [
            chance("draftkings", -150, 125, age=4),
            chance("draftkings", -110, -110, player="Kay", row=2),
        ],
    }

    lines = describe(by_book)

    assert lines[0] == "EVERY BOOK'S NUMBER for Underdog's lines. Only Pinnacle and FanDuel can pass a leg."
    assert "  Pinnacle: 1" in lines and "  FanDuel: 0" in lines
    assert "  DraftKings (shown only): 2" in lines and "  BetMGM (shown only): 0" in lines
    assert "  Priced by a shown-only book and by neither of Pinnacle and FanDuel: 1" in lines
    assert (
        "WORTH 3% OR MORE by some book: 1. By Pinnacle or FanDuel: 0. By shown-only books alone: 1." in lines
    )
    assert lines[-2] == "THE BEST 1, by the best number any book gives:"
    assert lines[-1] == (
        "  1. Jay OVER 9.5 points, pays 1x (Wizards at Celtics, Thu 12:10 AM). Pinnacle -6.5% (0 min old); "
        "FanDuel has no price on this line. Shown only: DraftKings +7.5% (4 min old)."
    )


def test_every_side_worth_the_minimum_is_listed_even_past_the_top():
    by_book = {
        "draftkings": [
            chance("draftkings", -150, 125),
            chance("draftkings", 125, -150, player="Kay", row=2),
        ]
    }

    lines = describe(by_book)

    assert "THE BEST 2, by the best number any book gives:" in lines
    assert "Pinnacle has no price on this line; FanDuel has no price on this line." in lines[-1]


def test_the_report_when_no_book_prices_a_line():
    assert describe({})[-1] == "No book prices any of the app's lines."


class Site:
    sport, usage = "basketball_nba", None

    def __init__(self, key, *, quotes=(), lines=(), cost=0):
        self.key, self.quotes, self.app_lines, self.cost = key, quotes, lines, cost
        self.read = 0
        if cost:
            self.usage = Usage(used=80, remaining=420)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def props_cost(self, markets, books):
        return self.cost

    def props(self, game_id, markets, books):
        self.read += 1
        return [
            PropQuote(book, book, market, player, Decimal(line), over, under, None)
            for book, market, player, line, over, under in self.quotes
            if market in markets and book in books
        ]

    def lines(self):
        game = ScheduledGame("a1", *TEAMS, TIP)
        return [
            AppLine(game, player, stat, Decimal(line), Decimal(1), Decimal(1))
            for player, stat, line in self.app_lines
        ]

    def games(self, start, end):
        return [ScheduledGame(f"{self.key}-1", *TEAMS, TIP)]


@pytest.fixture
def run(clean_engine, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", clean_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ODDS_API_KEY", "")
    config = yaml.safe_load((ROOT / "tests" / "config" / "collector.yaml").read_text())
    config["sources"]["the_odds_api"] = {
        "monthly_credits": 500,
        "books": ["draftkings"],
        "markets": ["player_points"],
    }
    config_file = tmp_path / "collector.yaml"
    config_file.write_text(yaml.safe_dump(config))
    strategy = yaml.safe_load((ROOT / "tests" / "config" / "strategy.yaml").read_text())
    strategy["shown_books"] = ["draftkings", "betmgm"]
    strategy_file = tmp_path / "strategy.yaml"
    strategy_file.write_text(yaml.safe_dump(strategy))
    paid = Site(
        "the_odds_api",
        cost=1,
        quotes=[
            ("draftkings", "player_points", "Jay", "9.5", -150, 125),
            ("betmgm", "player_points", "Jay", "9.5", -110, -110),
            ("caesars", "player_points", "Jay", "9.5", -500, 300),
        ],
    )
    sites = {
        "the_odds_api": paid,
        "pinnacle": Site("pinnacle", quotes=[("pinnacle", "player_points", "Jay", "9.5", -110, -110)]),
        "fanduel": Site("fanduel"),
    }
    for key, site in sites.items():
        monkeypatch.setitem(cli.PROVIDERS, key, lambda settings, sport, site=site: site)
    board = [("Jay", "points", "9.5")]
    monkeypatch.setattr(cli, "APPS", {key: lambda sport, key=key: Site(key, lines=board) for key in cli.APPS})
    monkeypatch.setattr(cli, "utc_now", lambda: NOW)

    def run(*options, answer=None):
        files = ["--config", str(config_file), "--strategy", str(strategy_file)]
        return CliRunner().invoke(cli.app, ["books", *options, *files], input=answer)

    run.paid, run.strategy_file, run.strategy = paid, strategy_file, strategy
    return run


def logged(engine):
    with engine.connect() as connection:
        rows = connection.execute(
            text("""
                SELECT sb.key, pp.side FROM practice_pick pp
                  JOIN prop_snapshot ps
                    ON ps.id = pp.fair_snapshot_id AND ps.captured_at = pp.fair_captured_at
                  JOIN sportsbook sb ON sb.id = ps.sportsbook_id ORDER BY sb.key
            """)
        )
        return [tuple(row) for row in rows]


def test_the_command_reads_shows_and_logs_the_shown_books(run, clean_engine):
    result = run("--yes")

    assert result.exit_code == 0, result.output
    assert (
        "2 shown-only books, 1 game in the next 24 hours: 1 credits of the 420 left this month."
        in result.output
    )
    assert (
        "  1. Jay OVER 9.5 points, pays 1x (Wizards at Celtics, Wed 7:10 PM). Pinnacle -6.5% (0 min old); "
        "FanDuel has no price on this line. Shown only: DraftKings +7.5% (0 min old); "
        "BetMGM -6.5% (0 min old)."
    ) in result.output
    # Only the books under shown_books are asked for, and each one's number is logged by itself.
    assert "caesars" not in result.output.lower()
    assert logged(clean_engine) == [("betmgm", "over"), ("draftkings", "over"), ("pinnacle", "over")]


def test_a_shown_book_does_not_flag_a_leg_for_the_tracker(run, clean_engine):
    run("--yes")
    with clean_engine.begin() as connection:
        connection.execute(text("UPDATE practice_pick SET rated_at = :at"), {"at": NOW})

    assert moves.track(clean_engine, minimum=0.03, books=["pinnacle", "fanduel"]) == 0
    assert moves.track(clean_engine, minimum=0.03, books=["draftkings"]) == 1


def test_the_command_asks_before_spending_and_reads_nothing_on_no(run, clean_engine):
    result = run(answer="n\n")

    assert "Read them?" in result.output
    assert run.paid.read == 0
    assert "the_odds_api: Not read, so no credits were used" in result.output or "Not read" in result.output
    assert ("draftkings", "over") not in logged(clean_engine)


def test_a_book_cannot_be_fair_and_shown(run):
    run.strategy_file.write_text(yaml.safe_dump({**run.strategy, "shown_books": ["pinnacle"]}))

    result = run("--yes")

    assert result.exit_code == 2
    assert "pinnacle is under fair_books and shown_books" in result.output
