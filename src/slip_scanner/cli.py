"""Command line interface."""

from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import create_engine

from slip_scanner.collector.board import BoardResult, PickemApp, pull_boards
from slip_scanner.collector.collect import (
    BudgetReached,
    OddsSource,
    SourceResult,
    check_budget,
    collect,
    collect_now,
    utc_now,
)
from slip_scanner.collector.config import CollectorConfig
from slip_scanner.collector.fanduel import FanDuel
from slip_scanner.collector.prizepicks import PrizePicks
from slip_scanner.collector.provider import OddsProvider, ProviderError
from slip_scanner.collector.the_odds_api import TheOddsApi
from slip_scanner.collector.underdog import Underdog
from slip_scanner.config import Settings, load_settings


def _the_odds_api(settings: Settings, sport: str) -> OddsProvider:
    api_key = settings.odds_api_key.get_secret_value()
    if not api_key:
        raise typer.BadParameter("ODDS_API_KEY is not set")
    return TheOddsApi(api_key, sport)


# Each takes the settings and the configured sport.
PROVIDERS: dict[str, Callable[[Settings, str], OddsProvider]] = {
    TheOddsApi.key: _the_odds_api,
    FanDuel.key: lambda settings, sport: FanDuel(sport),
}
# Each takes the configured sport.
APPS: dict[str, Callable[[str], PickemApp]] = {Underdog.key: Underdog, PrizePicks.key: PrizePicks}
GAMES_TO_CHECK = 5

ConfigPath = Annotated[Path, typer.Option("--config", exists=True, dir_okay=False)]
DEFAULT_CONFIG = Path("config/collector.yaml")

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


def _print_boards(boards: Iterable[BoardResult]) -> None:
    for board in boards:
        if board.error:
            typer.echo(f"{board.app}: {board.error}", err=True)
        else:
            typer.echo(f"{board.app}: {board.lines} lines found, {board.stored} stored")


def _print_sources(results: Iterable[SourceResult]) -> None:
    for result in results:
        if result.error:
            typer.echo(f"{result.source}: {result.error}", err=True)
        if result.note:
            typer.echo(f"{result.source}: {result.note}")
        for pull in result.pulls:
            typer.echo(
                f"{result.source} {pull.pull}: {pull.games_due} games due, {pull.games_collected} collected, "
                f"{pull.props} props, {pull.credits_used} credits"
            )
            for error_text in pull.errors:
                typer.echo(f"  {error_text}", err=True)


def _print_usage(sources: Iterable[OddsSource]) -> None:
    for source in sources:
        if usage := source.provider.usage:
            typer.echo(
                f"{source.provider.key} credits this month: {usage.used} used, {usage.remaining} remaining"
            )


@app.command("collect")
def collect_command(
    config_path: ConfigPath = DEFAULT_CONFIG,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what is due without spending credits.")
    ] = False,
) -> None:
    """Pull props for every game that is due now. Safe to run as often as you like."""
    settings = load_settings()
    config = CollectorConfig.load(config_path)
    with _sources(settings, config, config.sources) as sources:
        result = collect(
            create_engine(settings.database_url),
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
    if result.failed:
        raise typer.Exit(1)


@app.command("collect-now")
def collect_now_command(
    source_name: Annotated[
        str, typer.Argument(metavar="SOURCE", help="A source in the config, like fanduel")
    ],
    config_path: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Pull one source's odds for the next 24 hours now, whatever the schedule says.

    Free for fanduel. the_odds_api spends 1 credit per game and market.
    """
    settings = load_settings()
    with _sources(settings, CollectorConfig.load(config_path), [source_name]) as sources:
        result = collect_now(create_engine(settings.database_url), sources[0], clock=utc_now)
        _print_sources([result])
        _print_usage(sources)
    if result.failed:
        raise typer.Exit(1)


@app.command("collect-boards")
def collect_boards(config_path: ConfigPath = DEFAULT_CONFIG) -> None:
    """Store the configured apps' current lines now, whatever the schedule says. Free."""
    settings = load_settings()
    boards = pull_boards(create_engine(settings.database_url), _apps(CollectorConfig.load(config_path)))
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
