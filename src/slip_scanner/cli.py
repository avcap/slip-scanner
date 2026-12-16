"""Command line interface."""

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import create_engine

from slip_scanner.collector.collect import BudgetReached, check_budget, collect, utc_now
from slip_scanner.collector.config import CollectorConfig
from slip_scanner.collector.provider import OddsProvider, ProviderError
from slip_scanner.collector.the_odds_api import TheOddsApi
from slip_scanner.config import Settings, load_settings

# Each takes an API key and the configured sport.
PROVIDERS: dict[str, Callable[[str, str], OddsProvider]] = {TheOddsApi.key: TheOddsApi}
GAMES_TO_CHECK = 5

ConfigPath = Annotated[Path, typer.Option("--config", exists=True, dir_okay=False)]
DEFAULT_CONFIG = Path("config/collector.yaml")

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)


def _provider(settings: Settings, config: CollectorConfig) -> OddsProvider:
    if config.provider not in PROVIDERS:
        raise typer.BadParameter(f"Unknown provider {config.provider!r}; known: {', '.join(PROVIDERS)}")
    api_key = settings.odds_api_key.get_secret_value()
    if not api_key:
        raise typer.BadParameter("ODDS_API_KEY is not set")
    return PROVIDERS[config.provider](api_key, config.sport)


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
    with _provider(settings, config) as provider:
        try:
            result = collect(
                create_engine(settings.database_url), provider, config, clock=utc_now, dry_run=dry_run
            )
        except ProviderError as error:
            typer.echo(f"Could not list games: {error}", err=True)
            raise typer.Exit(1) from None
        if result.note:
            typer.echo(result.note)
        for pull in result.pulls:
            typer.echo(
                f"{pull.pull}: {pull.games_due} games due, {pull.games_collected} collected, "
                f"{pull.props} props, {pull.credits_used} credits"
            )
            for error_text in pull.errors:
                typer.echo(f"  {error_text}", err=True)
        if provider.usage:
            typer.echo(
                f"Credits this month: {provider.usage.used} used, {provider.usage.remaining} remaining"
            )
    if result.failed:
        raise typer.Exit(1)


@app.command("check-books")
def check_books(
    books: Annotated[list[str], typer.Argument(help="Book keys, for example: pinnacle fanduel")],
    config_path: ConfigPath = DEFAULT_CONFIG,
) -> None:
    """Show which books your plan returns props for. Costs at most 1 credit per book and market."""
    settings = load_settings()
    config = CollectorConfig.load(config_path)
    with _provider(settings, config) as provider:
        now = utc_now()
        try:
            games = [game for game in provider.games(now, now + timedelta(days=2)) if game.starts_at > now]
            games.sort(key=lambda game: game.starts_at)
            typer.echo(
                f"Checking {', '.join(config.markets)} in the next {min(len(games), GAMES_TO_CHECK)} games"
            )
            for book in books:
                found = 0
                for game in games[:GAMES_TO_CHECK]:
                    check_budget(provider, config)
                    found = len(provider.props(game.external_id, config.markets, [book]))
                    if found:
                        typer.echo(f"{book}: yes, {found} props for {game.away_team} at {game.home_team}")
                        break
                if not found:
                    typer.echo(f"{book}: none")
        except (ProviderError, BudgetReached) as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from None
        if provider.usage:
            typer.echo(
                f"Credits this month: {provider.usage.used} used, {provider.usage.remaining} remaining"
            )
