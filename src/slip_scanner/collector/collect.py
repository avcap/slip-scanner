"""One collector tick: work out which games are due, then pull the app boards and each source's odds."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import Engine

from slip_scanner.collector import store
from slip_scanner.collector.board import BoardResult, PickemApp, pull_boards
from slip_scanner.collector.config import CollectorConfig, SourceConfig
from slip_scanner.collector.provider import OddsProvider, ProviderError, ScheduledGame

Clock = Callable[[], datetime]
DuePulls = dict[str, list[ScheduledGame]]
MANUAL_PULL = "manual"


class BudgetReached(Exception):
    pass


@dataclass(frozen=True)
class OddsSource:
    provider: OddsProvider
    config: SourceConfig


@dataclass
class PullResult:
    pull: str
    games_due: int
    games_collected: int = 0
    props: int = 0
    credits_used: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class SourceResult:
    source: str
    pulls: list[PullResult] = field(default_factory=list)
    note: str | None = None
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None or any(pull.errors for pull in self.pulls)


@dataclass
class TickResult:
    sources: list[SourceResult] = field(default_factory=list)
    boards: list[BoardResult] = field(default_factory=list)
    note: str | None = None

    @property
    def failed(self) -> bool:
        return any(source.failed for source in self.sources) or any(board.error for board in self.boards)


def utc_now() -> datetime:
    return datetime.now(UTC)


def check_budget(source: OddsSource) -> None:
    """Raise unless one more props call is free or keeps the month below the limit."""
    usage, limit = source.provider.usage, source.config.monthly_credits
    cost = source.provider.props_cost(source.config.markets, source.config.books)
    if cost == 0:
        return
    if limit is None:
        raise BudgetReached("monthly_credits is not set, so spending is blocked")
    if usage is None:
        raise BudgetReached("The provider did not report credit usage, so spending is blocked")
    if usage.used + cost >= limit or usage.remaining < cost:
        raise BudgetReached(
            f"Credit limit: {usage.used} used, {usage.remaining} remaining, "
            f"next call costs up to {cost}, limit {limit}"
        )


def collect(
    engine: Engine,
    sources: Sequence[OddsSource],
    config: CollectorConfig,
    *,
    apps: Sequence[PickemApp] = (),
    clock: Clock = utc_now,
    dry_run: bool = False,
) -> TickResult:
    """Pull what is due. One source or app failing does not stop the others."""
    with store.collector_lock(engine) as acquired:
        if not acquired:
            return TickResult(note="Another collector is running")
        now = clock()
        tick = TickResult([SourceResult(source.provider.key) for source in sources])
        work: list[tuple[OddsSource, SourceResult, DuePulls]] = []
        for source, result in zip(sources, tick.sources, strict=True):
            try:
                games, due = _due_pulls(engine, source, config, now)
            except ProviderError as error:
                result.error = f"Could not list games: {error}"
                continue
            if due:
                work.append((source, result, due))
            else:
                result.note = f"Nothing due; {games} games left today"
        if dry_run:
            for _, result, due in work:
                result.note = "Dry run"
                result.pulls = [PullResult(name, len(games)) for name, games in due.items()]
            return tick
        if work:
            # Boards are free, so they are stored even when a source's credits are spent.
            tick.boards = pull_boards(engine, apps)
        for source, result, due in work:
            _run_pulls(engine, source, result, due, clock)
        return tick


def collect_now(engine: Engine, source: OddsSource, *, clock: Clock = utc_now) -> SourceResult:
    """Pull every game in the next 24 hours from one source, whatever the schedule says."""
    result = SourceResult(source.provider.key)
    with store.collector_lock(engine) as acquired:
        if not acquired:
            result.error = "Another collector is running"
            return result
        now = clock()
        try:
            games = [
                game for game in source.provider.games(now, now + timedelta(days=1)) if game.starts_at > now
            ]
        except ProviderError as error:
            result.error = f"Could not list games: {error}"
            return result
        if not games:
            result.note = "No games in the next 24 hours"
            return result
        _run_pulls(
            engine, source, result, {MANUAL_PULL: sorted(games, key=lambda game: game.starts_at)}, clock
        )
    return result


def _due_pulls(
    engine: Engine, source: OddsSource, config: CollectorConfig, now: datetime
) -> tuple[int, DuePulls]:
    """How many games are left today, and the ones due now for each pull."""
    today = now.astimezone(config.timezone).date()
    midnight = datetime.combine(today, time.min, config.timezone)
    end_of_day = datetime.combine(today + timedelta(days=1), time.min, config.timezone)
    games = [game for game in source.provider.games(now, end_of_day) if now < game.starts_at < end_of_day]
    with engine.begin() as connection:
        source_id = store.source_id(connection, source.provider.key)
        done = store.collected_pulls(connection, source_id, games, since=midnight)
    due = {
        name: sorted(
            (
                game
                for game in games
                if pull.is_due(game.starts_at, now, config.timezone) and (game.external_id, name) not in done
            ),
            key=lambda game: game.starts_at,
        )
        for name, pull in config.pulls.items()
    }
    return len(games), {name: pull_games for name, pull_games in due.items() if pull_games}


def _run_pulls(engine: Engine, source: OddsSource, result: SourceResult, due: DuePulls, clock: Clock) -> None:
    try:
        check_budget(source)
    except BudgetReached as error:
        result.note = str(error)
        return
    result.pulls = [_run_pull(engine, source, name, games, clock) for name, games in due.items()]


def _run_pull(
    engine: Engine, source: OddsSource, name: str, games: list[ScheduledGame], clock: Clock
) -> PullResult:
    provider, config = source.provider, source.config
    result = PullResult(name, len(games))
    requests = 0
    with engine.begin() as connection:
        source_id = store.source_id(connection, provider.key)
        run = store.start_run(connection, source_id, name)
    try:
        for game in games:
            if game.starts_at <= clock():
                continue
            check_budget(source)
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
                        connection, run=run, source=source_id, game=game, quotes=quotes, captured_at=clock()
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
