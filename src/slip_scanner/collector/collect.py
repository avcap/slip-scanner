"""One collector tick: work out which games are due, then pull them within budget."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import Engine

from slip_scanner.collector import store
from slip_scanner.collector.config import CollectorConfig
from slip_scanner.collector.provider import OddsProvider, ProviderError, ScheduledGame

Clock = Callable[[], datetime]


class BudgetReached(Exception):
    pass


@dataclass
class PullResult:
    pull: str
    games_due: int
    games_collected: int = 0
    props: int = 0
    credits_used: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class TickResult:
    pulls: list[PullResult] = field(default_factory=list)
    note: str | None = None

    @property
    def failed(self) -> bool:
        return any(pull.errors for pull in self.pulls)


def utc_now() -> datetime:
    return datetime.now(UTC)


def check_budget(provider: OddsProvider, config: CollectorConfig) -> None:
    """Raise unless one more props call keeps the month below the limit."""
    if provider.usage is None:
        raise BudgetReached("The provider did not report credit usage, so spending is blocked")
    cost = provider.props_cost(config.markets, config.books)
    if provider.usage.used + cost >= config.monthly_credits or provider.usage.remaining < cost:
        raise BudgetReached(
            f"Credit limit: {provider.usage.used} used, {provider.usage.remaining} remaining, "
            f"next call costs up to {cost}, limit {config.monthly_credits}"
        )


def collect(
    engine: Engine,
    provider: OddsProvider,
    config: CollectorConfig,
    *,
    clock: Clock = utc_now,
    dry_run: bool = False,
) -> TickResult:
    with store.collector_lock(engine) as acquired:
        if not acquired:
            return TickResult(note="Another collector is running")
        now = clock()
        today = now.astimezone(config.timezone).date()
        midnight = datetime.combine(today, time.min, config.timezone)
        end_of_day = datetime.combine(today + timedelta(days=1), time.min, config.timezone)
        games = [game for game in provider.games(now, end_of_day) if now < game.starts_at < end_of_day]

        with engine.begin() as connection:
            source = store.source_id(connection, provider.key)
            done = store.collected_pulls(connection, source, games, since=midnight)
        due = {
            name: sorted(
                (
                    game
                    for game in games
                    if pull.is_due(game.starts_at, now, config.timezone)
                    and (game.external_id, name) not in done
                ),
                key=lambda game: game.starts_at,
            )
            for name, pull in config.pulls.items()
        }
        due = {name: pull_games for name, pull_games in due.items() if pull_games}
        if not due:
            return TickResult(note=f"Nothing due; {len(games)} games left today")
        if dry_run:
            return TickResult(
                [PullResult(name, len(pull_games)) for name, pull_games in due.items()], "Dry run"
            )
        try:
            check_budget(provider, config)
        except BudgetReached as error:
            return TickResult(note=str(error))
        return TickResult(
            [_run_pull(engine, provider, config, source, name, due[name], clock) for name in due]
        )


def _run_pull(
    engine: Engine,
    provider: OddsProvider,
    config: CollectorConfig,
    source: int,
    name: str,
    games: list[ScheduledGame],
    clock: Clock,
) -> PullResult:
    result = PullResult(name, len(games))
    requests = 0
    with engine.begin() as connection:
        run = store.start_run(connection, source, name)
    try:
        for game in games:
            if game.starts_at <= clock():
                continue
            check_budget(provider, config)
            used_before = provider.usage.used if provider.usage else 0
            requests += 1
            try:
                quotes = provider.props(game.external_id, config.markets, config.books)
            except ProviderError as error:
                result.errors.append(f"{game.away_team} at {game.home_team}: {error}")
                if error.fatal:
                    break
                continue
            finally:
                if provider.usage:
                    result.credits_used += max(provider.usage.used - used_before, 0)
            if quotes:
                # One transaction per game: a later failure must not lose prices already paid for.
                with engine.begin() as connection:
                    store.store_props(
                        connection, run=run, source=source, game=game, quotes=quotes, captured_at=clock()
                    )
                result.games_collected += 1
                result.props += len(quotes)
    except BudgetReached as error:
        result.errors.append(str(error))
    except BaseException as error:
        result.errors.append(f"Crashed: {type(error).__name__}")
        raise
    finally:
        with engine.begin() as connection:
            store.finish_run(
                connection,
                run,
                requests=requests,
                credits_used=result.credits_used,
                usage=provider.usage,
                error="\n".join(result.errors) or None,
            )
    return result
