"""Command line interface."""

import json
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import Engine, create_engine

from slip_scanner import books, slip_log, slip_text
from slip_scanner.archive import ArchiveError, database_size, move_old_rows
from slip_scanner.collector import store as collector_store
from slip_scanner.collector.board import BoardResult, PickemApp, pull_boards
from slip_scanner.collector.collect import (
    EVERY_GAME,
    ONE_DAY,
    BudgetReached,
    OddsSource,
    SourceResult,
    check_budget,
    collect,
    collect_now,
    run_pull,
    utc_now,
)
from slip_scanner.collector.config import BeforeTipPull, CollectorConfig
from slip_scanner.collector.fanduel import FanDuel
from slip_scanner.collector.pinnacle import Pinnacle
from slip_scanner.collector.prizepicks import PrizePicks
from slip_scanner.collector.provider import OddsProvider, ProviderError, RefreshedOnAClock, ScheduledGame
from slip_scanner.collector.sleeper import Sleeper
from slip_scanner.collector.the_odds_api import TheOddsApi
from slip_scanner.collector.underdog import Underdog
from slip_scanner.comparison import text as comparison_text
from slip_scanner.comparison.compare import SIDES, AppChance
from slip_scanner.comparison.picks import AppPick
from slip_scanner.comparison.run import compare_run, rate_app_lines
from slip_scanner.config import Settings, load_settings
from slip_scanner.matching import STATS, game_key, player_key
from slip_scanner.payouts import Payouts, load_payouts
from slip_scanner.practice import gaps as practice_gaps
from slip_scanner.practice import moves as practice_moves
from slip_scanner.practice import report as practice_report
from slip_scanner.practice.espn import Espn
from slip_scanner.practice.grade import grade
from slip_scanner.slips import Leg, Rules, Strategy, best_slips, check_leg, check_slip, pick_for
from slip_scanner.watch import Watcher, WatchStopped


def _the_odds_api(settings: Settings, sport: str) -> OddsProvider:
    api_key = settings.odds_api_key.get_secret_value()
    if not api_key:
        raise typer.BadParameter("ODDS_API_KEY is not set")
    return TheOddsApi(api_key, sport)


# Each takes the settings and the configured sport.
PROVIDERS: dict[str, Callable[[Settings, str], OddsProvider]] = {
    TheOddsApi.key: _the_odds_api,
    Pinnacle.key: lambda settings, sport: Pinnacle(sport),
    FanDuel.key: lambda settings, sport: FanDuel(sport),
}
# Each takes the configured sport.
APPS: dict[str, Callable[[str], PickemApp]] = {
    Underdog.key: Underdog,
    Sleeper.key: Sleeper,
    PrizePicks.key: PrizePicks,
}
GAMES_TO_CHECK = 5

ConfigPath = Annotated[Path, typer.Option("--config", exists=True, dir_okay=False)]
DEFAULT_CONFIG = Path("config/collector.yaml")
PayoutsPath = Annotated[Path, typer.Option("--payouts", exists=True, dir_okay=False)]
DEFAULT_PAYOUTS = Path("config/payouts.yaml")
StrategyPath = Annotated[Path, typer.Option("--strategy", exists=True, dir_okay=False)]
DEFAULT_STRATEGY = Path("config/strategy.yaml")
# Where `slip` keeps the numbered legs of its last list, for checking a slip of them.
STATE_FOLDER = Path.home() / ".slip-scanner"
# `slip --wait` reads again this often, at most this many times: 20 minutes, more than Pinnacle takes to
# put up a new copy.
READ_EVERY_SECONDS = 120
READS_WHILE_WAITING = 10
# 60, except in tests.
WATCH_SECONDS_PER_MINUTE = 60
# `synced` reads a game this long after its stored price runs out. Pinnacle refuses a read in the first
# seconds after that, until its own website has fetched the new price: 2 to 8 seconds, measured 2026-12-19.
SYNCED_MARGIN_SECONDS = 10
# When the new price is not there yet, or a list of games could not be read, try again after this long.
SYNCED_RETRY_SECONDS = 15
SYNCED_LIST_TRIES = 4
SYNCED_PULL = "synced"

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)


@contextmanager
def _sources(settings: Settings, config: CollectorConfig, names: Iterable[str]) -> Iterator[list[OddsSource]]:
    """Open the named sources, and close them all at the end."""
    names = list(names)
    for known, where in ((PROVIDERS, "the program"), (config.sources, "the config")):
        if unknown := set(names) - set(known):
            raise typer.BadParameter(
                f"No source {', '.join(sorted(unknown))} in {where}; known: {', '.join(known)}"
            )
    with ExitStack() as stack:
        yield [
            OddsSource(stack.enter_context(PROVIDERS[name](settings, config.sport)), config.sources[name])
            for name in names
        ]


def _apps(config: CollectorConfig) -> list[PickemApp]:
    if unknown := set(config.apps) - set(APPS):
        raise typer.BadParameter(f"Unknown apps {', '.join(sorted(unknown))}; known: {', '.join(APPS)}")
    return [APPS[name](config.sport) for name in config.apps]


def _payouts(path: Path) -> Payouts:
    payouts = load_payouts(path)
    if unknown := set(payouts) - set(APPS):
        raise typer.BadParameter(
            f"Unknown apps {', '.join(sorted(unknown))} in {path}; known: {', '.join(APPS)}"
        )
    return payouts


def _print_boards(boards: Iterable[BoardResult]) -> None:
    for board in boards:
        if board.error:
            typer.echo(f"{board.app}: {board.error}", err=True)
        else:
            typer.echo(f"{board.app}: {len(board.lines)} lines, {board.new_lines} new or changed")


def _print_sources(results: Iterable[SourceResult]) -> None:
    for result in results:
        if result.error:
            typer.echo(f"{result.source}: {result.error}", err=True)
        if result.note:
            typer.echo(f"{result.source}: {result.note}")
        for pull in result.pulls:
            typer.echo(
                f"{result.source} {pull.pull}: {pull.games_due} games due, {pull.games_collected} collected, "
                f"{len(pull.prices)} props, {pull.new_prices} new or changed, {pull.credits_used} credits"
            )
            for error_text in pull.errors:
                typer.echo(f"  {error_text}", err=True)


def _may_spend(source: OddsSource, games: int) -> bool:
    """Say what reading these games costs, and ask."""
    provider, usage = source.provider, source.provider.usage
    cost = games * provider.props_cost(source.config.markets, source.config.books)
    left = f" of the {usage.remaining} left this month" if usage else ""
    books = " and ".join(comparison_text.seller(book) for book in source.config.books)
    slate = f"{games} {'game' if games == 1 else 'games'}"
    price = f"{cost} {'credit' if cost == 1 else 'credits'}"
    return typer.confirm(
        f"{books}, {slate} in the next 24 hours: {price}{left},"
        " and 1 more per stat to check a good bet twice. Read it?"
    )


def _print_usage(sources: Iterable[OddsSource]) -> None:
    for source in sources:
        if usage := source.provider.usage:
            typer.echo(
                f"{source.provider.key} credits this month: {usage.used} used, {usage.remaining} remaining"
            )


def _compare(
    engine: Engine,
    sources: list[OddsSource],
    config: CollectorConfig,
    payouts: Payouts,
    results: Sequence[SourceResult],
    boards: Sequence[BoardResult],
    *,
    show_all: bool = False,
    spend_credits: bool = False,
    until: datetime | None = None,
    also_rate_by: Sequence[str] = (),
) -> bool:
    """Compare and print the prices these pulls read. Returns whether everything could be read."""
    if not any(result.pulls for result in results):
        return True
    report = compare_run(
        engine,
        sources,
        config,
        payouts,
        results,
        boards,
        spend_credits=spend_credits,
        until=until,
        also_rate_by=also_rate_by,
        clock=utc_now,
    )
    typer.echo("")
    for line in comparison_text.describe(report, config, payouts, show_all=show_all):
        typer.echo(line)
    for error in report.errors:
        typer.echo(f"Second look: {error}", err=True)
    return not report.errors


@app.command("collect")
def collect_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    payouts_path: PayoutsPath = DEFAULT_PAYOUTS,
    strategy_path: StrategyPath = DEFAULT_STRATEGY,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what is due without spending credits.")
    ] = False,
) -> None:
    """Pull props for every game that is due now, and compare them. Safe to run as often as you like.

    The app lines are also rated by each fair book of the strategy, for the practice log.
    """
    settings = load_settings()
    config, payouts = CollectorConfig.load(config_path), _payouts(payouts_path)
    fair_books = Strategy.load(strategy_path).fair_books
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    with _sources(settings, config, config.sources) as sources:
        result = collect(
            engine,
            sources,
            config,
            apps=_apps(config),
            clock=utc_now,
            dry_run=dry_run,
        )
        if result.note:
            typer.echo(result.note)
        _print_boards(result.boards)
        _print_sources(result.sources)
        _print_usage(sources)
        compared = _compare(
            engine, sources, config, payouts, result.sources, result.boards, also_rate_by=fair_books
        )
    if result.failed or not compared:
        raise typer.Exit(1)


@app.command("compare")
def compare_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    payouts_path: PayoutsPath = DEFAULT_PAYOUTS,
    strategy_path: StrategyPath = DEFAULT_STRATEGY,
    show_all: Annotated[bool, typer.Option("--all", help="Show every line of the longer lists.")] = False,
    today: Annotated[bool, typer.Option("--today", help="Only games in the next 24 hours. Faster.")] = False,
    credits: Annotated[
        bool,
        typer.Option(
            "--credits",
            help="Also read the sources that cost credits, for the next 24 hours. Asks first.",
        ),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Spend the credits without asking.")] = False,
) -> None:
    """List the best picks of every game the free sources have, now."""
    settings = load_settings()
    config, payouts = CollectorConfig.load(config_path), _payouts(payouts_path)
    fair_books = Strategy.load(strategy_path).fair_books
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    names = [name for name, source in config.sources.items() if credits or source.monthly_credits is None]
    if not names:
        typer.echo(f"Every source in {config_path} costs credits. Add --credits to read them: it asks first.")
        raise typer.Exit(1)
    with _sources(settings, config, names) as sources:
        # The sources that ask come first, so that no price gets old while the question is open.
        ask = (lambda source, games: True) if yes else _may_spend
        window, until = (ONE_DAY, utc_now() + ONE_DAY) if today else (EVERY_GAME, None)
        asked = {
            source.provider.key: collect_now(engine, source, window=window, may_spend=ask, clock=utc_now)
            for source in sorted(sources, key=lambda source: source.is_free)
        }
        results = [asked[source.provider.key] for source in sources]
        boards = pull_boards(engine, _apps(config), clock=utc_now)
        _print_boards(boards)
        _print_sources(results)
        compared = _compare(
            engine,
            sources,
            config,
            payouts,
            results,
            boards,
            show_all=show_all,
            spend_credits=credits,
            until=until,
            also_rate_by=fair_books,
        )
        _print_usage(sources)
    if any(result.failed for result in results) or any(board.error for board in boards) or not compared:
        raise typer.Exit(1)


@app.command("watch")
def watch_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    payouts_path: PayoutsPath = DEFAULT_PAYOUTS,
    minutes: Annotated[
        int | None, typer.Option(min=1, help="Stop after this long. Otherwise it runs until Ctrl-C.")
    ] = None,
) -> None:
    """Keep reading, and say when an app moves a line or a pick becomes worth it. Never spends credits."""
    settings = load_settings()
    config, payouts = CollectorConfig.load(config_path), _payouts(payouts_path)
    fast = ", ".join(comparison_text.seller(name) for name in config.watch.apps)
    typer.echo(
        f"Reading {fast} every {config.watch.every_seconds} seconds and everything every "
        f"{config.watch.everything_every_seconds}, or longer with many games. Press Ctrl-C to stop."
    )
    free = [name for name, source in config.sources.items() if source.monthly_credits is None]
    if not free:
        # It read every book every 2 minutes, which is a full paid read each time. Founder, 2026-12-20.
        typer.echo(f"The watch is turned off: every source in {config_path} costs credits.", err=True)
        raise typer.Exit(1)
    with _sources(settings, config, free) as sources:
        watcher = Watcher(
            create_engine(settings.database_url, pool_pre_ping=True),
            sources,
            _apps(config),
            config,
            payouts,
            say=typer.echo,
            clock=utc_now,
        )
        try:
            watcher.run(utc_now() + timedelta(minutes=minutes) if minutes else None)
        except KeyboardInterrupt:
            typer.echo("Stopped")
        except WatchStopped as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from None


@app.command("failures")
def failures_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    runs: Annotated[int, typer.Option(help="How many failed reads to show, newest first.", min=1)] = 20,
) -> None:
    """List the newest reads that failed: when, which site, which game and why. Free: reads nothing new."""
    timezone = CollectorConfig.load(config_path).timezone
    with create_engine(load_settings().database_url).connect() as connection:
        failed = collector_store.failed_runs(connection, runs)
    if not failed:
        typer.echo("No failed reads are saved.")
        return
    typer.echo(f"FAILED READS, NEWEST FIRST: {len(failed)}. Every sport and every site.")
    for started_at, site, error in failed:
        when = f"{started_at.astimezone(timezone):%b %-d %-I:%M %p}"
        for reason in error.splitlines():
            typer.echo(f"  {when}  {comparison_text.seller(site)}  {reason}")


@app.command("grade")
def grade_command(config_path: ConfigPath = DEFAULT_CONFIG) -> None:
    """Grade the practice log's finished games from ESPN's box scores. Free."""
    config = CollectorConfig.load(config_path)
    with ExitStack() as stack:
        result = grade(
            create_engine(load_settings().database_url),
            {sport: stack.enter_context(Espn(sport)) for sport in STATS},
            timezone=config.timezone,
            now=utc_now(),
        )
    typer.echo(f"Graded {result.bets} practice bets and {result.picks} app picks in {result.games} games")
    typer.echo(f"Settled {slip_log.settle(create_engine(load_settings().database_url))} placed slips")
    if result.waiting:
        typer.echo(f"Not final yet: {'; '.join(result.waiting)}")
    if result.not_found:
        typer.echo(f"Not found at ESPN, so not graded: {', '.join(result.not_found)}")
    for error in result.errors:
        typer.echo(error, err=True)
    if result.errors:
        raise typer.Exit(1)


@app.command("practice")
def practice_command(
    config_path: ConfigPath = DEFAULT_CONFIG, payouts_path: PayoutsPath = DEFAULT_PAYOUTS
) -> None:
    """Show how the practice log's ratings and app picks have held up, archive included."""
    settings, config = load_settings(), CollectorConfig.load(config_path)
    unchecked = {app for app, payouts in _payouts(payouts_path).items() if not payouts.verified}
    if not settings.archive_database_url:
        typer.echo("ARCHIVE_DATABASE_URL is not set, so archived ratings are left out", err=True)
    with ExitStack() as stack:
        urls = [url for url in (settings.archive_database_url, settings.database_url) if url]
        connections = [stack.enter_context(create_engine(url).connect()) for url in urls]
        ratings = practice_report.load(connections, config.timezone)
        picks = practice_report.load_picks(connections, config.timezone)
    for line in practice_report.describe(
        ratings, picks, minimum=config.comparison.minimum_value, unchecked=unchecked
    ):
        typer.echo(line)


@app.command("books")
def books_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    payouts_path: PayoutsPath = DEFAULT_PAYOUTS,
    strategy_path: StrategyPath = DEFAULT_STRATEGY,
    app_name: Annotated[str, typer.Option("--app", help="The pick'em app.")] = "underdog",
    hours: Annotated[
        float, typer.Option(min=0.1, max=24, help="Only games that start within this many hours.")
    ] = 24,
    top: Annotated[int, typer.Option(min=1, help="How many of the best numbers to list.")] = 15,
    yes: Annotated[bool, typer.Option("--yes", help="Spend the credits without asking.")] = False,
) -> None:
    """Show every book's number for the app's lines, side by side. Costs credits: asks first.

    Reads the fair books, and the shown-only books of config/strategy.yaml from the source that charges.
    The shown-only books never pass a leg. Every book's number goes to the practice log, each book by itself,
    so the nightly grading shows how each one does.
    """
    settings = load_settings()
    config, payouts = CollectorConfig.load(config_path), _payouts(payouts_path)
    strategy = Strategy.load(strategy_path)
    fair_books, shown_books = strategy.fair_books, strategy.shown_books
    if not shown_books:
        raise typer.BadParameter(f"shown_books in {strategy_path} is empty")
    if both := set(fair_books) & set(shown_books):
        raise typer.BadParameter(f"{', '.join(sorted(both))} is under fair_books and shown_books")
    if app_name not in config.apps or app_name not in payouts:
        raise typer.BadParameter(f"{app_name} is not under apps in {config_path} and in {payouts_path}")
    paid = [name for name, source in config.sources.items() if source.monthly_credits is not None]
    if len(paid) != 1:
        raise typer.BadParameter(f"{config_path} needs one source that charges credits, to read the books")
    # The fair books the paid source has are read in the same call as the shown-only ones.
    paid_fair = [book for book in fair_books if book in config.sources[paid[0]].books]
    reads = config.sources[paid[0]].model_copy(update={"books": [*paid_fair, *shown_books]})
    config = config.model_copy(update={"sources": {**config.sources, paid[0]: reads}})
    free = [
        name
        for name, source in config.sources.items()
        if source.monthly_credits is None and set(fair_books) & set(source.books)
    ]
    window = timedelta(hours=hours)

    def ask(source: OddsSource, games: int) -> bool:
        cost = games * source.provider.props_cost(source.config.markets, source.config.books)
        usage = source.provider.usage
        left = f" of the {usage.remaining} left this month" if usage else ""
        slate = f"{games} {'game' if games == 1 else 'games'}"
        count = f"{len(shown_books)} shown-only books"
        if paid_fair:
            count = f"{len(paid_fair)} fair books and {count}"
        typer.echo(f"{count}, {slate} in the next {hours:g} hours: {cost} credits{left}.")
        return yes or typer.confirm("Read them?")

    engine = create_engine(settings.database_url, pool_pre_ping=True)
    with _sources(settings, config, [*paid, *free]) as sources:
        # The source that asks comes first, so that no price gets old while the question is open.
        results = [
            collect_now(engine, source, window=window, may_spend=ask, clock=utc_now) for source in sources
        ]
        boards = pull_boards(engine, [APPS[app_name](config.sport)], clock=utc_now)
        _print_boards(boards)
        _print_sources(results)
        _print_usage(sources)
    failed = any(result.failed for result in results) or any(board.error for board in boards)
    if not any(result.pulls for result in results):
        raise typer.Exit(1 if failed else 0)
    now = utc_now()
    rated = rate_app_lines(
        engine, config, payouts, results, boards, [*fair_books, *shown_books], until=now + window
    )
    by_book = {
        book: [item for item in chances if item.line.source == app_name]
        for book, chances in rated.by_book.items()
    }
    typer.echo(f"{rated.logged} new ratings saved to the practice log.")
    typer.echo("")
    for line in books.describe(
        books.sides(by_book, payouts[app_name], now),
        fair_books=fair_books,
        shown_books=shown_books,
        minimum=config.comparison.minimum_value,
        app=app_name,
        timezone=config.timezone,
        top=top,
    ):
        typer.echo(line)
    if failed:
        raise typer.Exit(1)


@app.command("moves")
def moves_command(
    config_path: ConfigPath = DEFAULT_CONFIG, strategy_path: StrategyPath = DEFAULT_STRATEGY
) -> None:
    """Mark each flagged leg by what the app did afterwards, and show how the flags have held up. Free."""
    config = CollectorConfig.load(config_path)
    engine = create_engine(load_settings().database_url, pool_pre_ping=True)
    fair_books = Strategy.load(strategy_path).fair_books
    practice_moves.track(engine, minimum=config.comparison.minimum_value, books=fair_books)
    with engine.connect() as connection:
        flags = practice_moves.load(connection)
    for line in practice_moves.describe(flags, config.timezone):
        typer.echo(line)


@app.command("gaps")
def gaps_command(
    config_path: ConfigPath = DEFAULT_CONFIG, strategy_path: StrategyPath = DEFAULT_STRATEGY
) -> None:
    """Compare each book's number with the app's, grade it, and show how it held up. Free."""
    config = CollectorConfig.load(config_path)
    engine = create_engine(load_settings().database_url, pool_pre_ping=True)
    now = utc_now()
    practice_gaps.track(engine, timezone=config.timezone, now=now, scans=tuple(config.pulls))
    with ExitStack() as stack:
        results = {sport: stack.enter_context(Espn(sport)) for sport in STATS}
        errors = practice_gaps.grade(engine, results, timezone=config.timezone, now=now)
    with engine.connect() as connection:
        rows = practice_gaps.load(connection)
    first = Strategy.load(strategy_path).fair_books
    # The line lag runs from the scan furthest from the start to the one nearest it.
    minutes = {
        name: pull.minutes_before_tip
        for name, pull in config.pulls.items()
        if isinstance(pull, BeforeTipPull)
    }
    scans = sorted(minutes, key=lambda name: -minutes[name])
    looks = (scans[0], scans[-1]) if len(scans) > 1 else None
    described = practice_gaps.describe(rows, first=first, timezone=config.timezone, now=now, looks=looks)
    for line in described:
        typer.echo(line)
    for error in errors:
        typer.echo(error, err=True)
    if errors:
        raise typer.Exit(1)


@app.command("archive")
def archive_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    delete: Annotated[
        bool, typer.Option("--delete", help="Then delete the rows that match from the live database.")
    ] = False,
) -> None:
    """Copy the live database's old rows to the archive, and check that the copy is the same."""
    settings, config = load_settings(), CollectorConfig.load(config_path)
    if not settings.archive_database_url:
        raise typer.BadParameter("ARCHIVE_DATABASE_URL is not set")
    live = create_engine(settings.database_url, pool_pre_ping=True)
    before = utc_now() - timedelta(days=config.storage.keep_days)
    typer.echo(f"Rows of games that started before {before.astimezone(config.timezone):%b %-d, %-I:%M %p}:")
    try:
        moved = move_old_rows(
            live, create_engine(settings.archive_database_url), before=before, delete_live=delete
        )
    except ArchiveError as error:
        typer.echo(f"Stopped: {error}", err=True)
        raise typer.Exit(1) from None
    for table in moved:
        typer.echo(f"  {table.name}: {table.matched} copied and the same, {table.deleted} deleted from live")
    typer.echo(f"The live database is now {database_size(live) / 1024**2:.0f} MB")


@app.command("collect-now")
def collect_now_command(
    source_name: Annotated[
        str, typer.Argument(metavar="SOURCE", help="A source in the config, like fanduel")
    ],
    config_path: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Pull one source's odds now, whatever the schedule says.

    Free for fanduel and pinnacle, for every game they list. the_odds_api spends 1 credit per game and
    market, for the next 24 hours, and asks first.
    """
    settings = load_settings()
    with _sources(settings, CollectorConfig.load(config_path), [source_name]) as sources:
        result = collect_now(
            create_engine(settings.database_url, pool_pre_ping=True),
            sources[0],
            may_spend=_may_spend,
            clock=utc_now,
        )
        _print_sources([result])
        _print_usage(sources)
    if result.failed:
        raise typer.Exit(1)


@app.command("collect-boards")
def collect_boards(config_path: ConfigPath = DEFAULT_CONFIG) -> None:
    """Save what changed on the configured apps now, whatever the schedule says. Free."""
    settings = load_settings()
    apps = _apps(CollectorConfig.load(config_path))
    boards = pull_boards(create_engine(settings.database_url, pool_pre_ping=True), apps, clock=utc_now)
    _print_boards(boards)
    if any(board.error for board in boards):
        raise typer.Exit(1)


@app.command("check-books")
def check_books(
    books: Annotated[list[str], typer.Argument(help="Book keys, for example: pinnacle fanduel")],
    config_path: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Show which books The Odds API returns props for. Costs at most 1 credit per book and market."""
    settings = load_settings()
    config = CollectorConfig.load(config_path)
    with _sources(settings, config, [TheOddsApi.key]) as [source]:
        provider, markets = source.provider, source.config.markets
        now = utc_now()
        try:
            games = [game for game in provider.games(now, now + timedelta(days=2)) if game.starts_at > now]
            games.sort(key=lambda game: game.starts_at)
            typer.echo(f"Checking {', '.join(markets)} in the next {min(len(games), GAMES_TO_CHECK)} games")
            for book in books:
                found = 0
                for game in games[:GAMES_TO_CHECK]:
                    check_budget(source)
                    found = len(provider.props(game.external_id, markets, [book]))
                    if found:
                        typer.echo(f"{book}: yes, {found} props for {game.away_team} at {game.home_team}")
                        break
                if not found:
                    typer.echo(f"{book}: none")
        except (ProviderError, BudgetReached) as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from None
        _print_usage([source])


@app.command("slip")
def slip_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    payouts_path: PayoutsPath = DEFAULT_PAYOUTS,
    strategy_path: StrategyPath = DEFAULT_STRATEGY,
    app_name: Annotated[str, typer.Option("--app", help="The pick'em app.")] = "underdog",
    legs: Annotated[
        str | None, typer.Option(help="Leg numbers from the last list, like 1,3. Checks a slip of them.")
    ] = None,
    payout: Annotated[
        float | None, typer.Option(help="The payout the app shows for the slip, boosts included, like 2.82.")
    ] = None,
    balance: Annotated[float | None, typer.Option(help="Your balance in the app, in dollars.")] = None,
    stake: Annotated[float | None, typer.Option(help="What you mean to stake, in dollars.")] = None,
    placed: Annotated[
        bool, typer.Option("--placed", help="Save the slip as placed, to be graded after the games.")
    ] = False,
    funds: Annotated[str | None, typer.Option(help="cash or bonus, for --placed.")] = None,
    wait: Annotated[
        bool, typer.Option("--wait", help="If a price is too old, wait for the next one, up to 20 minutes.")
    ] = False,
    keep_watching: Annotated[
        bool,
        typer.Option(
            "--keep-watching",
            help="List the legs again every few minutes, through the last stretch. Places nothing.",
        ),
    ] = False,
) -> None:
    """List the legs that pass the betting rules, or check a slip of them.

    Without --legs: reads the fair books and the app now, and lists the legs that pass, numbered, with the
    best slips. With --legs: reads them again and checks the slip at the payout the app shows. A slip that
    breaks a rule is refused.

    A fair book read from a source that charges costs its credits at every read, for the games of the next 24
    hours: it says how many it used. Then --keep-watching and --wait, which read again and again, are off.
    """
    settings = load_settings()
    config, payouts = CollectorConfig.load(config_path), _payouts(payouts_path)
    strategy = Strategy.load(strategy_path)
    rules = Rules.of(strategy, minimum_edge=config.comparison.minimum_value)
    if keep_watching and legs is not None:
        raise typer.BadParameter("--keep-watching only lists legs: leave --legs out")
    if keep_watching and config.sport not in strategy.watch_minutes:
        raise typer.BadParameter(f"watch_minutes in {strategy_path} has no {config.sport}")
    if app_name not in config.apps or app_name not in payouts:
        raise typer.BadParameter(f"{app_name} is not under apps in {config_path} and in {payouts_path}")
    if funds not in (None, "cash", "bonus"):
        raise typer.BadParameter("--funds is cash or bonus")
    money = {name: _money(name, value) for name, value in (("balance", balance), ("stake", stake))}
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    fair = [name for name, source in config.sources.items() if set(rules.fair_books) & set(source.books)]
    if unread := [
        book for book in rules.fair_books if not any(book in config.sources[n].books for n in fair)
    ]:
        raise typer.BadParameter(f"no source in {config_path} reads {', '.join(unread)}")
    charges = any(config.sources[name].monthly_credits is not None for name in fair)
    if charges and (keep_watching or wait):
        # Each further read is paid for in full. Founder, 2026-12-20.
        typer.echo(
            "--keep-watching and --wait are turned off: every read of the fair books costs credits.", err=True
        )
        raise typer.Exit(1)
    # A source that charges reads only the fair books: no other book it is set up for can pass a leg.
    config = config.model_copy(
        update={
            "sources": {
                name: source
                if source.monthly_credits is None or name not in fair
                else source.model_copy(
                    update={"books": tuple(book for book in source.books if book in rules.fair_books)}
                )
                for name, source in config.sources.items()
            }
        }
    )
    state = STATE_FOLDER / f"legs-{config.sport}-{app_name}.json"
    if legs is not None:
        if payout is None or money["balance"] is None:
            raise typer.BadParameter("checking a slip needs --payout and --balance")
        wanted = _saved_legs(state, legs)
    with _sources(settings, config, fair) as sources:

        def read() -> tuple[dict[str, list[AppChance]], bool]:
            results = [collect_now(engine, source, window=ONE_DAY, clock=utc_now) for source in sources]
            boards = pull_boards(engine, [APPS[app_name](config.sport)], clock=utc_now)
            _print_boards(boards)
            _print_sources(results)
            if charges:
                _print_usage(sources)
            failed = any(result.failed for result in results) or any(board.error for board in boards)
            if not any(result.pulls for result in results):
                return {}, failed
            rated = rate_app_lines(
                engine, config, payouts, results, boards, rules.fair_books, until=utc_now() + ONE_DAY
            )
            return {
                book: [item for item in chances if item.line.source == app_name]
                for book, chances in rated.by_book.items()
            }, failed

        chances, failed = read()
        if legs is None:
            every = strategy.watch_every_minutes
            scans = strategy.watch_minutes[config.sport] // every + 1 if keep_watching else 1
            # Every scan shows its list, because the lines keep moving: a leg that passes now can be gone
            # at the next scan. The numbers of the newest list are the ones a slip is checked by.
            for scan in range(1, scans + 1):
                if keep_watching:
                    now = utc_now().astimezone(config.timezone)
                    typer.echo(f"\n{now:%-I:%M %p}  SCAN {scan} of {scans}")
                worth = _worth_legs(chances, rules, payouts)
                _show_legs(worth, chances, rules, payouts, app_name, money["balance"], config, state)
                if scan == scans:
                    break
                typer.echo(f"\nNext scan in {every} minutes.")
                time.sleep(every * WATCH_SECONDS_PER_MINUTE)
                chances, failed = read()
            if keep_watching:
                minutes = strategy.watch_minutes[config.sport]
                typer.echo(f"\nSTOPPED WATCHING after {minutes} minutes.")
            if failed:
                raise typer.Exit(1)
            return

        assert payout is not None and money["balance"] is not None  # Checked before reading.
        reads = 0
        while True:
            found, missing = _find_legs(wanted, chances, payouts, config)
            now = utc_now()
            checked = [check_leg(picks, now, rules) for picks in found]
            stale_only = all(leg.worth_it for leg in checked) and any(leg.stale for leg in checked)
            if not (wait and stale_only and not missing and reads < READS_WHILE_WAITING):
                break
            typer.echo("Every price that likes a leg is too old. Reading again in 2 minutes...")
            time.sleep(READ_EVERY_SECONDS)
            reads += 1
            chances, failed = read()
        check = check_slip(
            checked,
            payout=payout,
            balance=money["balance"],
            stake=money["stake"],
            rules=rules,
            missing=missing,
        )
        typer.echo("")
        for line in slip_text.verdict(check, rules=rules, timezone=config.timezone):
            typer.echo(line)
        if placed:
            if missing:
                typer.echo(
                    "Not saved: a leg is not on the app now. Add it to bets/placed_slips.yaml by hand."
                )
            elif money["stake"] is None:
                raise typer.BadParameter("--placed needs --stake")
            else:
                with engine.begin() as connection:
                    slip_id = slip_log.save_slip(
                        connection,
                        check,
                        app=app_name,
                        stake=money["stake"],
                        balance=money["balance"],
                        funds=funds,
                        placed_at=utc_now(),
                    )
                typer.echo(f"Saved as placed slip {slip_id}. `slip-scanner grade` grades it after the games.")
    if failed or not check.passed:
        raise typer.Exit(1)


@app.command("synced")
def synced_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    payouts_path: PayoutsPath = DEFAULT_PAYOUTS,
    strategy_path: StrategyPath = DEFAULT_STRATEGY,
    app_name: Annotated[str, typer.Option("--app", help="The pick'em app.")] = "underdog",
) -> None:
    """Read the fair books at the same moment, through the last stretch before the games. Free.

    Pinnacle hands out a stored copy of each game's prices and replaces it every 15 minutes or so. This waits
    for each game's new copy, reads it, and reads the other fair books and the app right then. Those books'
    ratings go to the practice log as a series of their own, next to their ordinary ones. It lists the legs
    that pass but numbers none: a slip is listed and checked with `slip`, as always. Places nothing.
    """
    settings = load_settings()
    config, payouts = CollectorConfig.load(config_path), _payouts(payouts_path)
    strategy = Strategy.load(strategy_path)
    rules = Rules.of(strategy, minimum_edge=config.comparison.minimum_value)
    if config.sport not in strategy.watch_minutes:
        raise typer.BadParameter(f"watch_minutes in {strategy_path} has no {config.sport}")
    if app_name not in config.apps or app_name not in payouts:
        raise typer.BadParameter(f"{app_name} is not under apps in {config_path} and in {payouts_path}")
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    fair = [
        name
        for name, source in config.sources.items()
        if source.monthly_credits is None and set(rules.fair_books) & set(source.books)
    ]
    zone = config.timezone
    with _sources(settings, config, fair) as sources:
        timed = [source for source in sources if isinstance(source.provider, RefreshedOnAClock)]
        if len(timed) != 1:
            raise typer.BadParameter(f"{config_path} needs one fair book that says when its next price comes")
        [leader] = timed
        clock = leader.provider
        assert isinstance(clock, RefreshedOnAClock)
        followers = [source for source in sources if source is not leader]
        synced_books = {book for source in followers for book in source.config.books}
        lead = comparison_text.seller(leader.provider.key)

        def key(game: ScheduledGame) -> object:
            return game_key(game.home_team, game.away_team, game.starts_at, zone)

        def listed(source: OddsSource) -> list[ScheduledGame]:
            now = utc_now()
            games = source.provider.games(now, now + ONE_DAY)
            return [game for game in games if game.starts_at > now]

        minutes = strategy.watch_minutes[config.sport]
        until = utc_now() + timedelta(minutes=minutes)
        typer.echo(
            f"Reading in sync with {lead} for {minutes} minutes, until {until.astimezone(zone):%-I:%M %p}."
        )
        limit = timedelta(seconds=strategy.synced_within_seconds)
        due: dict[object, datetime] = {}
        # How many times in a row a game's new price was not there when it was due.
        misses: dict[object, int] = {}
        failed, reads, unlisted = False, 0, 0
        while True:
            try:
                games = {key(game): game for game in listed(leader)}
                theirs = [(source, {key(game): game for game in listed(source)}) for source in followers]
            except ProviderError as error:
                unlisted += 1
                if unlisted > SYNCED_LIST_TRIES or utc_now() > until:
                    typer.echo(f"Stopped: a book's games could not be listed: {error}", err=True)
                    raise typer.Exit(1) from None
                time.sleep(SYNCED_RETRY_SECONDS)
                continue
            unlisted = 0
            for name, game in games.items():
                if name in due:
                    continue
                # After a miss, wait longer each time: 15 seconds, 30, 60, then 5 minutes.
                missed = misses.get(name, 0)
                pause = min(SYNCED_RETRY_SECONDS * 2 ** (missed - 1), 300) if missed else 0
                try:
                    left = clock.next_price_in(game.external_id) + timedelta(seconds=SYNCED_MARGIN_SECONDS)
                except ProviderError:
                    # The copy has just run out, and the new one is not there yet.
                    left = timedelta(seconds=SYNCED_RETRY_SECONDS)
                due[name] = utc_now() + max(left, timedelta(seconds=pause))
            # A price that comes after the game has started is of no use.
            due = {name: when for name, when in due.items() if name in games and when < games[name].starts_at}
            if not due:
                typer.echo(f"{lead} has no new price coming before a game in the next 24 hours starts.")
                break
            name, when = min(due.items(), key=lambda item: item[1])
            if when > until:
                break
            del due[name]
            game = games[name]
            time.sleep(max((when - utc_now()).total_seconds(), 0))
            teams = f"{game.away_team} at {game.home_team}"
            pull = run_pull(engine, leader, SYNCED_PULL, [game], utc_now)
            stamps = [price.quote.updated_at or price.read_at for price in pull.prices]
            said = f"{utc_now().astimezone(zone):%-I:%M:%S %p}  {teams}: "
            if not stamps or utc_now() - max(stamps) > limit:
                misses[name] = misses.get(name, 0) + 1
                why = "; ".join(pull.errors) or (
                    f"its price was made {max(stamps).astimezone(zone):%-I:%M:%S %p}"
                    if stamps
                    else "no prices"
                )
                typer.echo(f"{said}{lead} had no new price yet ({why}). Not counted as in sync.")
                continue
            misses.pop(name, None)
            pulls = [(leader, pull)] + [
                (source, run_pull(engine, source, SYNCED_PULL, [listed_games[name]], utc_now))
                for source, listed_games in theirs
                if name in listed_games
            ]
            results = [SourceResult(source.provider.key, pulls=[pull]) for source, pull in pulls]
            boards = pull_boards(engine, [APPS[app_name](config.sport)], clock=utc_now)
            failed = failed or any(result.failed for result in results) or any(b.error for b in boards)
            for result in results:
                for error_text in result.pulls[0].errors:
                    typer.echo(f"  {error_text}", err=True)
            for board in boards:
                if board.error:
                    typer.echo(f"{board.app}: {board.error}", err=True)
            rated = rate_app_lines(
                engine,
                config,
                payouts,
                results,
                boards,
                rules.fair_books,
                until=utc_now() + ONE_DAY,
                synced_books=synced_books,
            )
            reads += 1
            times = [f"{lead} price made {max(stamps).astimezone(zone):%-I:%M:%S %p}"]
            for source, theirs_pull in pulls[1:]:
                seller = comparison_text.seller(source.provider.key)
                if theirs_pull.prices:
                    times.append(
                        f"{seller} read {theirs_pull.prices[0].read_at.astimezone(zone):%-I:%M:%S %p}"
                    )
                else:
                    times.append(f"{seller} has no prices")
            typer.echo(f"{said}{'; '.join(times)}. {rated.logged} new ratings saved.")
            chances = {
                book: [item for item in items if item.line.source == app_name]
                for book, items in rated.by_book.items()
            }
            for line in slip_text.synced_legs(_worth_legs(chances, rules, payouts), zone):
                typer.echo(line)
        typer.echo(f"\nSTOPPED after {minutes} minutes: {reads} reads in sync with {lead}.")
    if failed:
        raise typer.Exit(1)


@app.command("my-slips")
def my_slips_command(config_path: ConfigPath = DEFAULT_CONFIG) -> None:
    """Show every placed slip saved with `slip --placed`, with its legs' results and the money. Free."""
    engine = create_engine(load_settings().database_url)
    slip_log.settle(engine)
    with engine.connect() as connection:
        slips = slip_log.records(connection)
    for line in slip_log.describe(slips, CollectorConfig.load(config_path).timezone):
        typer.echo(line)


def _money(name: str, value: float | None) -> Decimal | None:
    if value is None:
        return None
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise typer.BadParameter(f"--{name} is an amount in dollars, like 130 or 2.50") from None
    if amount <= 0:
        raise typer.BadParameter(f"--{name} must be more than 0")
    return amount


def _worth_legs(chances: Mapping[str, Sequence[AppChance]], rules: Rules, payouts: Payouts) -> list[Leg]:
    """The legs some fair book finds worth it, best first."""
    now = utc_now()
    # Each side of each line, as every fair book that prices the line rates it.
    sides: dict[tuple[object, ...], dict[str, AppPick]] = {}
    for book, items in chances.items():
        for item in items:
            for side in SIDES:
                pick = pick_for(item, side, payouts.get(item.line.source))
                sides.setdefault((item.key, item.line.line, side), {})[book] = pick
    checked = [check_leg(picks, now, rules) for picks in sides.values()]
    return sorted((leg for leg in checked if leg.worth_it), key=lambda leg: leg.pick.edge or 0, reverse=True)


def _show_legs(
    worth: Sequence[Leg],
    chances: Mapping[str, Sequence[AppChance]],
    rules: Rules,
    payouts: Payouts,
    app_name: str,
    balance: Decimal | None,
    config: CollectorConfig,
    state: Path,
) -> None:
    """Print the numbered legs with the best slips, and keep the numbers for `slip --legs`."""
    if not any(chances.values()):
        typer.echo(
            f"\n{rules.fair_names} has no prices for the {comparison_text.seller(app_name)} lines "
            "in the next 24 hours."
        )
    suggestions = best_slips(worth, payouts[app_name])
    typer.echo("")
    for line in slip_text.leg_list(
        worth, suggestions, app=app_name, rules=rules, balance=balance, timezone=config.timezone
    ):
        typer.echo(line)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps({"listed_at": utc_now().isoformat(), "legs": [_saved(leg) for leg in worth]}, indent=1)
    )


def _saved(leg: Leg) -> dict[str, str]:
    line = leg.pick.item.line
    assert line.game is not None  # Lines without a game are not compared.
    return {
        "home_team": line.game.home_team,
        "away_team": line.game.away_team,
        "starts_at": line.game.starts_at.isoformat(),
        "player": line.player,
        "stat": leg.pick.item.key.stat,
        "line": str(line.line),
        "side": leg.pick.side,
        "text": leg.text,
    }


def _saved_legs(state: Path, numbers: str) -> list[dict[str, str]]:
    """The legs with these numbers in the last list."""
    if not state.exists():
        raise typer.BadParameter("no list of legs yet: run `slip-scanner slip` without --legs first")
    saved = json.loads(state.read_text())
    if utc_now() - datetime.fromisoformat(saved["listed_at"]) > ONE_DAY:
        raise typer.BadParameter("the last list of legs is over a day old: run `slip-scanner slip` first")
    try:
        chosen = [int(number) for number in numbers.split(",")]
    except ValueError:
        raise typer.BadParameter("--legs is leg numbers from the list, like 1,3") from None
    listed = saved["legs"]
    if unknown := [number for number in chosen if not 1 <= number <= len(listed)]:
        raise typer.BadParameter(f"the last list has no leg {', '.join(map(str, unknown))}")
    if len(set(chosen)) < len(chosen):
        raise typer.BadParameter("a leg is in --legs twice")
    return [listed[number - 1] for number in chosen]


def _find_legs(
    wanted: Sequence[dict[str, str]],
    chances: Mapping[str, Sequence[AppChance]],
    payouts: Payouts,
    config: CollectorConfig,
) -> tuple[list[dict[str, AppPick]], list[str]]:
    """The saved legs in this read, each as every fair book that prices it rates it, and the ones none has."""
    found: list[dict[str, AppPick]] = []
    missing: list[str] = []
    for leg in wanted:
        game = game_key(
            leg["home_team"], leg["away_team"], datetime.fromisoformat(leg["starts_at"]), config.timezone
        )
        key = (game, player_key(leg["player"]), leg["stat"], Decimal(leg["line"]))
        picks = {
            book: pick_for(item, leg["side"], payouts.get(item.line.source))
            for book, items in chances.items()
            for item in items
            if (*item.key, item.line.line) == key
        }
        if picks:
            found.append(picks)
        else:
            missing.append(leg["text"])
    return found, missing
