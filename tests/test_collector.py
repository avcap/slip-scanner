from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from slip_scanner import cli
from slip_scanner.collector import store
from slip_scanner.collector.board import AppLine, pull_boards
from slip_scanner.collector.collect import OddsSource, collect, collect_now
from slip_scanner.collector.config import CollectorConfig, SourceConfig
from slip_scanner.collector.provider import PropQuote, ProviderError, ScheduledGame, Usage
from slip_scanner.config import Settings
from slip_scanner.db.models import (
    BoardImport,
    BoardLine,
    CollectorRun,
    Game,
    PlayerAlias,
    PropSnapshot,
    Source,
    StatAlias,
)

ET = ZoneInfo("America/New_York")
CONFIG_FILE = Path(__file__).parents[1] / "config" / "collector.yaml"
CONFIG = CollectorConfig.load(CONFIG_FILE)
PAID = CONFIG.sources["the_odds_api"]


def at(hour, minute=0, day=16):
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


EARLY = ScheduledGame("early", "Home 1", "Away 1", at(19))
LATE = ScheduledGame("late", "Home 2", "Away 2", at(22, 30))


class FakeProvider:
    """Charges like the real one: one credit per answer with props, nothing for an empty answer."""

    key = "fake"

    def __init__(self, *games, used=0, allowance=500):
        self.all_games = games
        self.used, self.allowance = used, allowance
        self.no_props, self.failures, self.calls = set(), {}, []
        self.usage = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def _report(self):
        self.usage = Usage(self.used, self.allowance - self.used)

    def games(self, start, end):
        self._report()
        return [game for game in self.all_games if start <= game.starts_at <= end]

    def props_cost(self, markets, books):
        return len(markets)

    def props(self, game_id, markets, books):
        self.calls.append(game_id)
        if game_id in self.failures:
            raise self.failures[game_id]
        if game_id in self.no_props:
            return []
        self.used += len(markets)
        self._report()
        return [
            PropQuote(
                books[0], books[0].title(), market, f"Player {game_id}", Decimal("24.5"), -130, 100, None
            )
            for market in markets
        ]


def tick(engine, provider, now, **options):
    """Run one tick for one source, and return the source's result with the boards and note of the tick."""
    result = collect(engine, [OddsSource(provider, PAID)], CONFIG, clock=lambda: now, **options)
    [source] = result.sources or [None]
    return SimpleNamespace(
        pulls=source.pulls if source else [],
        note=result.note or source.note,
        error=source and source.error,
        boards=result.boards,
        failed=result.failed,
    )


def rows(engine, model):
    with Session(engine) as session:
        return session.scalars(select(model).order_by(model.id)).all()


def test_each_game_is_pulled_once_in_the_morning_and_once_near_its_own_tip(clean_engine):
    provider = FakeProvider(EARLY, LATE)
    start = at(9)
    for step in range(60):  # Every 15 minutes from 9:00 to 23:45.
        tick(clean_engine, provider, start + timedelta(minutes=15 * step))

    with Session(clean_engine) as session:
        pulled = session.execute(
            select(Game.external_id, CollectorRun.pull, PropSnapshot.captured_at)
            .join(PropSnapshot, PropSnapshot.game_id == Game.id)
            .join(CollectorRun, CollectorRun.id == PropSnapshot.collector_run_id)
            .order_by(PropSnapshot.captured_at, Game.external_id)
        ).all()
    assert [tuple(row) for row in pulled] == [
        ("early", "morning", at(10)),
        ("late", "morning", at(10)),
        ("early", "closing", at(18, 15)),
        ("late", "closing", at(21, 45)),
    ]
    assert provider.used == 4


def test_what_is_stored(clean_engine):
    result = tick(clean_engine, FakeProvider(EARLY, used=10), at(18, 30))
    assert (result.pulls[0].pull, result.pulls[0].props, result.failed) == ("closing", 1, False)

    [snapshot], [run] = rows(clean_engine, PropSnapshot), rows(clean_engine, CollectorRun)
    assert (snapshot.line, snapshot.over_price, snapshot.under_price) == (Decimal("24.5"), -130, 100)
    assert snapshot.captured_at == at(18, 30)
    assert (run.status, run.requests_made, run.credits_used, run.quota_remaining) == ("succeeded", 1, 1, 489)
    [player], [stat] = rows(clean_engine, PlayerAlias), rows(clean_engine, StatAlias)
    assert (player.raw_name, player.player_id) == ("Player early", None)
    assert (stat.raw_name, stat.stat_type_id) == ("player_points", None)


def test_props_not_posted_yet_are_retried_for_free(clean_engine):
    provider = FakeProvider(EARLY)
    provider.no_props = {"early"}
    tick(clean_engine, provider, at(10))
    assert (provider.used, rows(clean_engine, PropSnapshot)) == (0, [])
    provider.no_props = set()
    tick(clean_engine, provider, at(10, 15))
    tick(clean_engine, provider, at(10, 30))
    assert provider.used == 1


def test_started_games_are_never_pulled(clean_engine):
    provider = FakeProvider(EARLY)
    assert "Nothing due" in tick(clean_engine, provider, at(19)).note
    assert provider.calls == []


def test_games_on_other_days_are_not_pulled(clean_engine):
    provider = FakeProvider(ScheduledGame("tomorrow", "H", "A", at(19, day=17)))
    tick(clean_engine, provider, at(10))
    assert provider.calls == []


def test_a_postponed_game_is_pulled_again_on_its_new_day(clean_engine):
    tick(clean_engine, FakeProvider(EARLY), at(10))
    moved = FakeProvider(ScheduledGame("early", "Home 1", "Away 1", at(19, day=18)))
    tick(clean_engine, moved, at(10, day=18))
    assert moved.calls == ["early"]
    [game] = rows(clean_engine, Game)
    assert game.starts_at == at(19, day=18)


def test_spending_stops_below_the_monthly_limit(clean_engine):
    provider = FakeProvider(EARLY, LATE, used=498, allowance=1000)
    result = tick(clean_engine, provider, at(10))
    assert provider.used == 499
    assert "Credit limit" in result.pulls[0].errors[0]

    later = tick(clean_engine, provider, at(10, 15))
    assert (later.pulls, provider.used) == ([], 499)
    assert "Credit limit" in later.note
    assert len(rows(clean_engine, CollectorRun)) == 1


def test_spending_stops_when_usage_is_unknown(clean_engine):
    provider = FakeProvider(EARLY)
    provider._report = lambda: None
    assert "did not report" in tick(clean_engine, provider, at(10)).note
    assert provider.calls == []


def test_one_bad_game_does_not_block_the_others(clean_engine):
    provider = FakeProvider(EARLY, LATE)
    provider.failures = {"early": ProviderError("HTTP 404")}
    result = tick(clean_engine, provider, at(10))
    assert (provider.calls, result.pulls[0].games_collected) == (["early", "late"], 1)
    [run] = rows(clean_engine, CollectorRun)
    assert (run.status, run.error) == ("failed", "Away 1 at Home 1: HTTP 404")


def test_a_fatal_error_stops_the_run(clean_engine):
    provider = FakeProvider(EARLY, LATE)
    provider.failures = {"early": ProviderError("HTTP 401 INVALID_KEY", fatal=True)}
    assert tick(clean_engine, provider, at(10)).failed
    assert provider.calls == ["early"]


def test_a_crash_closes_the_run(clean_engine):
    provider = FakeProvider(EARLY)
    provider.failures = {"early": KeyError("bookmakers")}
    with pytest.raises(KeyError):
        tick(clean_engine, provider, at(10))
    [run] = rows(clean_engine, CollectorRun)
    assert (run.status, run.error) == ("failed", "Crashed: KeyError")


def test_two_collectors_cannot_run_at_once(clean_engine):
    provider = FakeProvider(EARLY)
    with store.collector_lock(clean_engine):
        assert tick(clean_engine, provider, at(10)).note == "Another collector is running"
    assert provider.calls == []
    assert tick(clean_engine, provider, at(10)).pulls


class FreeProvider(FakeProvider):
    """Like FanDuel: no credits, and no usage to report."""

    key = "free"

    def _report(self):
        pass

    def props_cost(self, markets, books):
        return 0


def both(paid, free):
    config = SourceConfig(books=("fanduel",), markets=("player_points", "player_rebounds"))
    return [OddsSource(paid, PAID), OddsSource(free, config)]


def test_sources_are_pulled_and_stored_separately(clean_engine):
    paid, free = FakeProvider(EARLY), FreeProvider(EARLY)
    for _ in range(2):  # The second tick finds both done.
        collect(clean_engine, both(paid, free), CONFIG, clock=lambda: at(10))
    assert (paid.calls, free.calls) == (["early"], ["early"])
    runs = rows(clean_engine, CollectorRun)
    assert [(run.status, run.credits_used, run.quota_remaining) for run in runs] == [
        ("succeeded", 1, 499),
        ("succeeded", 0, None),
    ]
    assert len(rows(clean_engine, PropSnapshot)) == 3
    assert len(rows(clean_engine, Game)) == 2


def test_one_source_failing_does_not_stop_the_other(clean_engine):
    def refuse(start, end):
        raise ProviderError("HTTP 403", fatal=True)

    for broken in (0, 1):
        providers = [FakeProvider(EARLY), FreeProvider(EARLY)]
        providers[broken].games = refuse
        result = collect(clean_engine, both(*providers), CONFIG, clock=lambda: at(10))
        assert result.sources[broken].error == "Could not list games: HTTP 403"
        assert result.sources[1 - broken].pulls[0].games_collected == 1
        assert result.failed


def test_a_free_source_runs_when_the_credits_are_spent(clean_engine):
    paid, free = FakeProvider(EARLY, used=500), FreeProvider(EARLY)
    result = collect(clean_engine, both(paid, free), CONFIG, clock=lambda: at(10))
    assert "Credit limit" in result.sources[0].note
    assert (paid.calls, result.sources[1].pulls[0].props) == ([], 2)


def test_a_paid_source_needs_a_limit(clean_engine):
    provider = FakeProvider(EARLY)
    source = OddsSource(provider, PAID.model_copy(update={"monthly_credits": None}))
    result = collect(clean_engine, [source], CONFIG, clock=lambda: at(10))
    assert "monthly_credits is not set" in result.sources[0].note
    assert provider.calls == []


def test_collect_now_ignores_the_schedule_and_leaves_the_scheduled_pulls_due(clean_engine):
    tomorrow = ScheduledGame("tomorrow", "H", "A", at(1, day=17))
    later = ScheduledGame("later", "H", "A", at(9, day=17))
    provider = FreeProvider(EARLY, tomorrow, later)
    source = both(None, provider)[1]
    result = collect_now(clean_engine, source, clock=lambda: at(8))
    assert provider.calls == ["early", "tomorrow"]
    assert (result.pulls[0].pull, result.pulls[0].props) == ("manual", 4)
    collect(clean_engine, [source], CONFIG, clock=lambda: at(10))
    assert provider.calls == ["early", "tomorrow", "early"]


def test_dry_run_spends_nothing(clean_engine):
    provider = FakeProvider(EARLY, LATE)
    result = tick(clean_engine, provider, at(10), dry_run=True)
    assert [(pull.pull, pull.games_due) for pull in result.pulls] == [("morning", 2)]
    assert (provider.calls, rows(clean_engine, CollectorRun)) == ([], [])


class FakeApp:
    key = "fake_app"

    def __init__(self, *lines, error=None):
        self.board, self.error, self.calls = list(lines), error, 0

    def lines(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.board


POINTS = AppLine(EARLY, "Player early", "points", Decimal("24.5"), Decimal("1.1"), Decimal("0.84"))
STEALS = AppLine(None, "Player early", "steals", Decimal("0.5"), Decimal("1"), None)


def test_boards_are_stored_with_each_pull(clean_engine):
    app = FakeApp(POINTS, STEALS)
    tick(clean_engine, FakeProvider(EARLY), at(9), apps=[app])
    assert app.calls == 0
    result = tick(clean_engine, FakeProvider(EARLY), at(10), apps=[app])
    assert [(board.app, board.lines, board.stored) for board in result.boards] == [("fake_app", 2, 2)]

    points, steals = rows(clean_engine, BoardLine)
    assert (points.line, points.over_multiplier, points.under_multiplier) == (
        Decimal("24.5"),
        Decimal("1.1"),
        Decimal("0.84"),
    )
    assert (steals.over_multiplier, steals.under_multiplier, steals.game_id) == (Decimal("1"), None, None)
    [board] = rows(clean_engine, BoardImport)
    with Session(clean_engine) as session:
        game, source = session.get(Game, points.game_id), session.get(Source, board.source_id)
    assert (game.external_id, game.source_id) == ("early", source.id)
    assert (source.key, source.kind, board.adapter) == ("fake_app", "pickem_app", "fake_app")


def test_every_board_pull_is_kept_and_repeated_lines_are_stored_once(clean_engine):
    assert pull_boards(clean_engine, [FakeApp(POINTS, POINTS)])[0].stored == 1
    assert pull_boards(clean_engine, [FakeApp(POINTS)])[0].stored == 1
    assert (len(rows(clean_engine, BoardImport)), len(rows(clean_engine, BoardLine))) == (2, 2)


def test_an_empty_board_leaves_no_rows(clean_engine):
    assert pull_boards(clean_engine, [FakeApp()])[0].error is None
    assert rows(clean_engine, BoardImport) == []


def test_a_failed_board_does_not_stop_the_odds_or_other_apps(clean_engine):
    apps = [FakeApp(error=ProviderError("HTTP 426")), FakeApp(POINTS)]
    result = tick(clean_engine, FakeProvider(EARLY), at(10), apps=apps)
    assert [board.error for board in result.boards] == ["HTTP 426", None]
    assert (result.failed, result.pulls[0].props, len(rows(clean_engine, BoardLine))) == (True, 1, 1)


def test_boards_are_stored_when_the_credits_are_spent(clean_engine):
    result = tick(clean_engine, FakeProvider(EARLY, used=500), at(10), apps=[FakeApp(POINTS)])
    assert "Credit limit" in result.note
    assert result.boards[0].stored == 1


def test_dry_run_does_not_read_boards(clean_engine):
    app = FakeApp(POINTS)
    tick(clean_engine, FakeProvider(EARLY), at(10), apps=[app], dry_run=True)
    assert app.calls == 0


@pytest.mark.parametrize(
    "change",
    [
        {"sources": {}},
        {"sources": {"fake": {"books": [], "markets": ["player_points"]}}},
        {"sources": {"fake": {"books": ["pinnacle"], "markets": ["player_points", "player_points"]}}},
        {"sources": {"fake": {"books": ["pinnacle"], "markets": ["player_points"], "monthly_credits": 0}}},
        {"timezone": "Mars/Olympus"},
        {"pulls": {}},
        {"pulls": {"morning": {"from": "12:00", "until": "10:00"}}},
        {"pulls": {"closing": {"minutes_before_tip": 0}}},
        {"booksies": ["pinnacle"]},
        {"apps": ["underdog", "underdog"]},
    ],
)
def test_config_is_validated(change):
    valid = {
        "sport": "basketball_nba",
        "timezone": "America/New_York",
        "sources": {"fake": {"books": ["pinnacle"], "markets": ["player_points"]}},
        "pulls": {"morning": {"from": "10:00", "until": "12:00"}},
    }
    CollectorConfig.model_validate(valid)
    with pytest.raises(ValidationError):
        CollectorConfig.model_validate(valid | change)


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_database_url_always_uses_psycopg(scheme):
    assert Settings(database_url=f"{scheme}://u:p@host/db").database_url == "postgresql+psycopg://u:p@host/db"


@pytest.fixture
def run_cli(monkeypatch):
    def run(provider, *arguments, url="postgresql://unused", app=None, free=None):
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setenv("ODDS_API_KEY", "secret-key")
        monkeypatch.setitem(cli.PROVIDERS, "the_odds_api", lambda settings, sport: provider)
        monkeypatch.setitem(cli.PROVIDERS, "fanduel", lambda settings, sport: free or FreeProvider())
        monkeypatch.setattr(cli, "APPS", dict.fromkeys(CONFIG.apps, lambda sport: FakeApp()))
        monkeypatch.setitem(cli.APPS, "underdog", lambda sport: app or FakeApp())
        return CliRunner().invoke(cli.app, [*arguments, "--config", str(CONFIG_FILE)])

    return run


def test_check_books_command(run_cli, monkeypatch):
    monkeypatch.setattr(cli, "utc_now", lambda: at(10))
    provider = FakeProvider(EARLY, LATE)
    real_props = provider.props
    provider.props = lambda game, markets, books: (
        [] if books == ["pinnacle"] else real_props(game, markets, books)
    )
    result = run_cli(provider, "check-books", "pinnacle", "fanduel")
    assert result.exit_code == 0
    assert "pinnacle: none" in result.output
    assert "fanduel: yes, 1 props for Away 1 at Home 1" in result.output
    assert provider.used == 1


def test_collect_command_exit_codes(run_cli, clean_engine, monkeypatch):
    monkeypatch.setattr(cli, "utc_now", lambda: at(18, 30))
    url = clean_engine.url.render_as_string(hide_password=False)
    provider = FakeProvider(EARLY)
    provider.failures = {"early": ProviderError("HTTP 502")}
    failed = run_cli(provider, "collect", url=url)
    assert (failed.exit_code, "HTTP 502" in failed.output) == (1, True)
    provider.failures = {}
    assert run_cli(provider, "collect", url=url).exit_code == 0


def test_collect_boards_command(run_cli, clean_engine):
    url = clean_engine.url.render_as_string(hide_password=False)
    result = run_cli(None, "collect-boards", url=url, app=FakeApp(POINTS))
    assert (result.exit_code, "fake_app: 1 lines found, 1 stored" in result.output) == (0, True)
    failed = run_cli(None, "collect-boards", url=url, app=FakeApp(error=ProviderError("HTTP 426")))
    assert (failed.exit_code, "HTTP 426" in failed.output) == (1, True)


def test_collect_now_command(run_cli, clean_engine, monkeypatch):
    monkeypatch.setattr(cli, "utc_now", lambda: at(8))
    url = clean_engine.url.render_as_string(hide_password=False)
    result = run_cli(None, "collect-now", "fanduel", url=url, free=FreeProvider(EARLY))
    assert (result.exit_code, "free manual: 1 games due, 1 collected" in result.output) == (0, True)
    unknown = run_cli(None, "collect-now", "draftkings", url=url)
    assert (unknown.exit_code != 0, "No source draftkings" in unknown.output) == (True, True)


def test_unknown_apps_are_rejected(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setattr(cli, "APPS", {})
    result = CliRunner().invoke(cli.app, ["collect-boards", "--config", str(CONFIG_FILE)])
    assert result.exit_code != 0
    assert "Unknown apps prizepicks, underdog" in result.output


def test_the_odds_api_needs_a_key(monkeypatch):
    monkeypatch.setattr(
        cli, "load_settings", lambda: Settings(database_url="postgresql://unused", odds_api_key="")
    )
    result = CliRunner().invoke(cli.app, ["collect", "--config", str(CONFIG_FILE)])
    assert result.exit_code != 0
    assert "ODDS_API_KEY is not set" in result.output
