"""The commands that compare prices and keep the practice log, from the sites' answers to the printed text."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from slip_scanner import cli
from slip_scanner.collector.board import AppLine
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage
from slip_scanner.db.models import CollectorRun, PracticeBet, PracticePick
from slip_scanner.practice.espn import GameResult, GameState, PlayerResult
from slip_scanner.watch import Watcher

CONFIG_FILE = Path(__file__).parent / "collector_with_paid_source.yaml"
TEAMS = ("Boston Celtics", "Washington Wizards")
TIP = datetime(2026, 12, 17, 0, 10, tzinfo=UTC)
BEFORE, AFTER = TIP - timedelta(minutes=30), TIP + timedelta(hours=8)


class Site:
    """Stands in for a book, an app and ESPN."""

    sport, usage = "basketball_nba", None

    def __init__(self, key, over=None, under=None, *, error=None):
        self.key, self.prices, self.error = key, (over, under), error

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def props_cost(self, markets, books):
        return 0

    def props(self, game_id, markets, books):
        if self.error:
            raise self.error
        line = Decimal("9.5")
        return [PropQuote(self.key, self.key, "player_points", "Baylor Scheierman", line, *self.prices, None)]

    def lines(self):
        if self.error:
            raise self.error
        game = ScheduledGame("a1", *TEAMS, TIP)
        return [AppLine(game, "Baylor Scheierman", "points", Decimal("9.5"), Decimal(1), Decimal(1))]

    def games(self, start, end=None):
        if end is None:
            return [GameResult("e1", *TEAMS, TIP, GameState.FINAL, ("2", "27"))]
        return [ScheduledGame(f"{self.key}-1", *TEAMS, TIP)]

    def players(self, game):
        if self.error:
            raise self.error
        return [PlayerResult("Baylor Scheierman", True, {"player_points": 14})]


@pytest.fixture
def run(clean_engine, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", clean_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ODDS_API_KEY", "")

    def run(command, *options, now=BEFORE, typed=None, **errors):
        books = {"pinnacle": (114, -144), "fanduel": (-113, -113)}
        for key, prices in books.items():
            site = Site(key, *prices, error=errors.get(key))
            monkeypatch.setitem(cli.PROVIDERS, key, lambda settings, sport, site=site: site)
        apps = {key: lambda sport, key=key: Site(key, error=errors.get(key)) for key in cli.APPS}
        monkeypatch.setattr(cli, "APPS", apps)
        monkeypatch.setattr(cli, "Espn", lambda sport: Site("espn", error=errors.get("espn")))
        monkeypatch.setattr(cli, "utc_now", lambda: now)
        files = ["--config", str(CONFIG_FILE)]
        if command in ("collect", "compare", "moves", "gaps"):
            files += ["--strategy", str(CONFIG_FILE.parent / "config" / "strategy.yaml")]
        return CliRunner().invoke(cli.app, [command, *options, *files], input=typed)

    return run


def test_from_the_prices_to_the_graded_report(run, clean_engine):
    """A real bet from 2026-12-16: the under was worth +5.2%, and he scored 14."""
    compared = run("compare")  # Works without a key for The Odds API, so it cannot spend credits.
    assert compared.exit_code == 0, compared.output
    for expected in (
        "underdog: 1 lines, 1 new or changed",
        "CHECKED TWICE: 1\n  FanDuel: Baylor Scheierman UNDER 9.5 points at -113, edge +5.2%",
        "FANDUEL, BEST FIRST: 1 picks",
        "PRIZEPICKS, BEST FIRST: 1 picks",
        "NOT CHECKED BY YOU: these payouts are from https://www.prizepicks.com/help-center/payouts",
        # 55.8% against the 54.2% that a 6-pick Flex needs.
        "   +3.0%   55.8%   54.2%  Baylor Scheierman UNDER 9.5 points (Wizards at Celtics, Wed 7:10 PM)",
        "UNDERDOG, BEST FIRST: 1 picks\n  Edge: for a 2-pick Standard entry, the easiest one.",
        "   +4.4%   55.8%   53.5%  Baylor Scheierman UNDER 9.5 points (Wizards at Celtics, Wed 7:10 PM)",
        "SLEEPER, BEST FIRST: 1 picks\n  Edge: every pick shows its own payout,",
        "  -44.2%   55.8%  100.0%  Baylor Scheierman UNDER 9.5 points, pays 1x",
        "EDGE OF 3.0% OR MORE, ONE LOOK: 1\n  Underdog: +4.4%",
        "Practice log: 2 ratings and 6 app picks added.",  # Each of the 3 by Pinnacle and by FanDuel.
    ):
        assert expected in compared.output
    with Session(clean_engine) as session:
        assert [run.pull for run in session.scalars(select(CollectorRun).order_by(CollectorRun.id))] == [
            "manual",
            "manual",
            "recheck",
            "recheck",
        ]

    assert "Graded 0 practice bets and 0 app picks in 0 games" in run("grade").output
    graded = run("grade", now=AFTER)
    assert (graded.exit_code, "Graded 2 practice bets and 6 app picks in 1 games" in graded.output) == (
        0,
        True,
    )
    report = run("practice")
    assert report.exit_code == 0
    assert "Ratings: 1 lost, 1 won" in report.output
    assert [line.split()[:2] for line in report.output.splitlines() if "flagged" in line] == [
        ["flagged", "1"]
    ]
    # Pinnacle makes the under the better side, which lost. FanDuel has it even, and the over won.
    assert "App picks: 3 lost, 3 won\n" in report.output
    every_pick_once = report.output.split("Early against late")[0]
    table = [
        line.split()[:6] for line in every_pick_once.splitlines() if "only one game" in line or "By " in line
    ]
    assert [row for row in table if row[0] in ("By", "prizepicks", "sleeper", "underdog")] == [
        ["By", "Pinnacle's", "fair", "price:"],
        ["prizepicks", "1", "1", "55.8%", "0.0%", "54.2%"],
        ["sleeper", "1", "1", "55.8%", "0.0%", "100.0%"],
        ["underdog", "1", "1", "55.8%", "0.0%", "53.5%"],
        ["By", "FanDuel's", "fair", "price:"],
        ["prizepicks", "1", "1", "50.0%", "100.0%", "54.2%"],
        ["sleeper", "1", "1", "50.0%", "100.0%", "100.0%"],
        ["underdog", "1", "1", "50.0%", "100.0%", "53.5%"],
    ]
    assert '"needed" may be wrong: prizepicks, sleeper, underdog' in report.output
    with Session(clean_engine) as session:
        picks = session.scalars(select(PracticePick)).all()
        # Neither book sent a stamp here, so each price is as old as its read.
        assert {pick.fair_priced_at for pick in picks} == {BEFORE}
        assert {(pick.side, pick.result, pick.actual_value) for pick in picks} == {
            ("under", "lost", 14),
            ("over", "won", 14),
        }
        flagged = session.scalars(select(PracticeBet).where(PracticeBet.flagged)).one()
        assert (flagged.side, flagged.result, flagged.actual_value) == ("under", "lost", 14)


def test_compare_uses_the_payouts_in_the_file(run, tmp_path):
    payouts = tmp_path / "payouts.yaml"
    entry = "entries: [{name: 2-pick, picks: 2, pays: {2: 4}}]"
    payouts.write_text(f"underdog: {{verified: true, source: the app, {entry}}}")
    output = run("compare", "--payouts", str(payouts)).output
    underdog, prizepicks = output.split("UNDERDOG, BEST FIRST")[1].split("PRIZEPICKS, BEST FIRST")
    assert "ONE LOOK: 1\n  Underdog: +11.6%" in output
    assert "+11.6%   55.8%   50.0%  Baylor Scheierman UNDER" in underdog
    assert "NOT CHECKED" not in output
    assert "No edge: its payouts are not in config/payouts.yaml." in prizepicks

    payouts.write_text(f"prizepick: {{verified: true, source: the app, {entry}}}")
    wrong = run("compare", "--payouts", str(payouts))
    assert (wrong.exit_code, "Unknown apps prizepick" in wrong.output) == (2, True)


def test_sources_that_cost_credits_are_only_read_when_asked(run, monkeypatch):
    paid = Site("the_odds_api", -113, -113)
    paid.usage = Usage(65, 435)
    paid.props_cost = lambda markets, books: 1
    opened = []
    monkeypatch.setitem(cli.PROVIDERS, "the_odds_api", lambda settings, sport: opened.append(sport) or paid)
    assert "credits this month" not in run("compare").output
    assert opened == []

    # The site stands in for one game, at 1 credit.
    question = "1 game in the next 24 hours: 1 credit of the 435 left this month, and 1 more per stat"
    refused = run("compare", "--credits", now=BEFORE + timedelta(minutes=1), typed="n\n")
    assert question in refused.output
    assert "the_odds_api: Not read, so no credits were used" in refused.output
    assert "FANDUEL, BEST FIRST: 1 picks" in refused.output  # The free ones are still compared.
    agreed = run("compare", "--credits", now=BEFORE + timedelta(minutes=2), typed="y\n")
    assert "the_odds_api manual: 1 games due, 1 collected" in agreed.output
    assert "the_odds_api credits this month: 65 used, 435 remaining" in agreed.output
    unasked = run("compare", "--credits", "--yes", now=BEFORE + timedelta(minutes=3))
    assert (question in unasked.output, "the_odds_api manual" in unasked.output) == (False, True)
    assert opened == ["basketball_nba"] * 3


def test_compare_today(run):
    assert "UNDERDOG, BEST FIRST: 1 picks" in run("compare", "--today").output
    far = run("compare", "--today", now=TIP - timedelta(days=3)).output
    assert "UNDERDOG, BEST FIRST" not in far
    assert "PRICES IN THIS READ" not in far


def test_collect_now_also_asks(run, monkeypatch):
    paid = Site("the_odds_api", -113, -113)
    paid.props_cost = lambda markets, books: 1
    monkeypatch.setitem(cli.PROVIDERS, "the_odds_api", lambda settings, sport: paid)
    assert "Not read, so no credits were used" in run("collect-now", "the_odds_api", typed="n\n").output


def test_watch_command(run, monkeypatch):
    waits = []

    def stop(seconds):
        waits.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr("time.sleep", stop)
    monkeypatch.setattr(Watcher.__init__, "__kwdefaults__", {"clock": cli.utc_now, "sleep": stop})
    result = run("watch", "--minutes", "5")
    assert (result.exit_code, waits) == (0, [30])
    assert (
        "Reading Underdog, Sleeper every 30 seconds and everything every 120, or longer with many"
        in result.output
    )
    assert "WORTH IT  FanDuel: Baylor Scheierman UNDER 9.5 points at -113, edge +5.2%" in result.output
    assert "UNCHECKED Underdog: +4.4%" in result.output
    assert result.output.endswith("Stopped\n")


@pytest.mark.parametrize("site", ["pinnacle", "fanduel", "underdog"])
def test_compare_reports_a_site_that_could_not_be_read(run, site):
    result = run("compare", **{site: ProviderError("HTTP 403", fatal=True)})
    assert (result.exit_code, "HTTP 403" in result.output) == (1, True)
    assert ("CHECKED TWICE: 1" in result.output) == (site == "underdog")


def test_grade_reports_a_box_score_that_could_not_be_read(run, clean_engine):
    run("compare")
    result = run("grade", now=AFTER, espn=ProviderError("HTTP 502"))
    assert (result.exit_code, "Washington Wizards at Boston Celtics, Dec 16: HTTP 502" in result.output) == (
        1,
        True,
    )
    with Session(clean_engine) as session:
        assert set(session.scalars(select(PracticeBet.result))) == {"pending"}


def test_an_empty_practice_log(run):
    result = run("practice")
    assert (result.exit_code, result.stdout) == (0, "Ratings: none\n")
    assert "archived ratings are left out" in result.stderr


def test_archive_command(run, archive_engine, monkeypatch):
    assert "ARCHIVE_DATABASE_URL is not set" in run("archive").output
    run("compare")
    run("grade", now=AFTER)
    url = archive_engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("ARCHIVE_DATABASE_URL", url)
    later = TIP + timedelta(days=14, hours=1)
    assert "practice_pick: 0 copied and the same, 0 deleted" in run("archive", "--delete", now=AFTER).output
    assert "practice_bet: 2 copied and the same, 0 deleted" in run("archive", now=later).output
    assert "Ratings: 1 lost, 1 won" in run("practice").output  # In both databases, and counted once.
    moved = run("archive", "--delete", now=later)
    assert (moved.exit_code, "practice_bet: 2 copied and the same, 2 deleted" in moved.output) == (0, True)
    assert "practice_pick: 6 copied and the same, 6 deleted" in moved.output
    report = run("practice").output
    assert "Ratings: 1 lost, 1 won" in report and "App picks: 3 lost" in report

    monkeypatch.setenv("ARCHIVE_DATABASE_URL", url.replace("_archive_test", "_test"))
    same = run("archive", "--delete", now=later)
    assert (same.exit_code, "are the same database" in same.output) == (1, True)
