"""One collector tick: work out which games are due, then pull the app boards and each source's odds."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import Engine

from slip_scanner.collector import store
from slip_scanner.collector.board import BoardResult, PickemApp, pull_boards
from slip_scanner.collector.config import BeforeTipPull, CollectorConfig, SourceConfig
from slip_scanner.collector.provider import OddsProvider, ProviderError, ScheduledGame
from slip_scanner.matching import GameKey, game_key

Clock = Callable[[], datetime]
DuePulls = dict[str, list[ScheduledGame]]
MANUAL_PULL = "manual"
# A free source is read for every game it lists, and one that charges only for the next day's.
EVERY_GAME = timedelta(days=365)
ONE_DAY = timedelta(days=1)


class BudgetReached(Exception):
    pass


@dataclass(frozen=True)
class OddsSource:
    provider: OddsProvider
    config: SourceConfig

    @property
    def is_free(self) -> bool:
        return self.provider.props_cost(self.config.markets, self.config.books) == 0


@dataclass
class PullResult:
    pull: str
    games: list[ScheduledGame]
    collected: list[ScheduledGame] = field(default_factory=list)
    prices: list[store.SavedPrice] = field(default_factory=list)
    credits_used: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def games_due(self) -> int:
        return len(self.games)

    @property
    def games_collected(self) -> int:
        return len(self.collected)

    @property
    def new_prices(self) -> int:
        """How many prices were new or had changed, so were saved."""
        return sum(price.is_new for price in self.prices)


@dataclass
class SourceResult:
    source: str
    pulls: list[PullResult] = field(default_factory=list)
    note: str | None = None
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None or any(pull.errors for pull in self.pulls)

    @property
    def prices(self) -> list[store.SavedPrice]:
        return [price for pull in self.pulls for price in pull.prices]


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
    with store.collector_lock(engine, config.sport) as acquired:
        if not acquired:
            return TickResult(note="Another collector is running")
        now = clock()
        tick = TickResult([SourceResult(source.provider.key) for source in sources])
        work: list[tuple[OddsSource, SourceResult, DuePulls]] = []
        listed: list[tuple[OddsSource, SourceResult, list[ScheduledGame]]] = []
        for source, result in zip(sources, tick.sources, strict=True):
            try:
                games, due = _due_pulls(engine, source, config, now)
            except ProviderError as error:
                result.error = f"Could not list games: {error}"
                continue
            listed.append((source, result, games))
            if due:
                work.append((source, result, due))
            else:
                result.note = f"Nothing due; {len(games)} games left today"
        if dry_run:
            for _, result, due in work:
                result.note = "Dry run"
                result.pulls = [PullResult(name, games) for name, games in due.items()]
            return tick
        if work:
            # Boards are free, so they are stored even when a source's credits are spent.
            tick.boards = pull_boards(engine, apps, clock=clock)
        for source, result, due in work:
            _run_pulls(engine, source, result, due, clock)
        _complete_free_games(engine, listed, config, clock)
        return tick


def _complete_free_games(
    engine: Engine,
    listed: Sequence[tuple[OddsSource, SourceResult, list[ScheduledGame]]],
    config: CollectorConfig,
    clock: Clock,
) -> None:
    """Read a game again from the free sources that already had it, when another one only just got it.

    Books post a game's props at different times, and only prices from the same run are compared.
    """
    free = [(source, result, games) for source, result, games in listed if source.is_free]

    def key(game: ScheduledGame) -> GameKey:
        return game_key(game.home_team, game.away_team, game.starts_at, config.timezone)

    new = {
        name: {
            key(game)
            for _, result, _ in free
            for pull in result.pulls
            if pull.pull == name
            for game in pull.collected
        }
        for name in config.pulls
    }
    tried = [{key(game) for pull in result.pulls for game in pull.games} for _, result, _ in free]
    for (source, result, games), done in zip(free, tried, strict=True):
        for name, keys in new.items():
            missing = [game for game in games if key(game) in keys - done and game.starts_at > clock()]
            if missing:
                result.note = None
                result.pulls.append(run_pull(engine, source, name, missing, clock))
                done.update(key(game) for game in missing)


def collect_now(
    engine: Engine,
    source: OddsSource,
    *,
    window: timedelta = EVERY_GAME,
    may_spend: Callable[[OddsSource, int], bool] = lambda source, games: True,
    clock: Clock = utc_now,
) -> SourceResult:
    """Pull every game in the window from one source, whatever the schedule says.

    A source that charges is only read for the next 24 hours, and only if `may_spend` agrees to the number of
    games.
    """
    result = SourceResult(source.provider.key)
    now = clock()
    if not source.is_free:
        window = min(window, ONE_DAY)
    try:
        games = [game for game in source.provider.games(now, now + window) if game.starts_at > now]
    except ProviderError as error:
        result.error = f"Could not list games: {error}"
        return result
    if not games:
        result.note = "No games in the next 24 hours" if window == ONE_DAY else "No games listed"
        return result
    if not source.is_free and not may_spend(source, len(games)):
        result.note = "Not read, so no credits were used"
        return result
    with store.collector_lock(engine, source.provider.sport) as acquired:
        if not acquired:
            result.error = "Another collector is running"
            return result
        _run_pulls(
            engine, source, result, {MANUAL_PULL: sorted(games, key=lambda game: game.starts_at)}, clock
        )
    return result


def _due_pulls(
    engine: Engine, source: OddsSource, config: CollectorConfig, now: datetime
) -> tuple[list[ScheduledGame], DuePulls]:
    """The games left today, and the ones due now for each pull."""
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
                if pull.is_due(game.starts_at, now, config.timezone)
                and (game.external_id, name) not in done
                and not _a_later_scan_is_due(name, game, config, now)
            ),
            key=lambda game: game.starts_at,
        )
        for name, pull in config.pulls.items()
    }
    return games, {name: pull_games for name, pull_games in due.items() if pull_games}


def _a_later_scan_is_due(name: str, game: ScheduledGame, config: CollectorConfig, now: datetime) -> bool:
    """Whether a scan closer to the start than this one is due too. Then only that one is read.

    A game first reached in the last minutes would otherwise be read twice in a row, and paid for twice.
    """
    pull = config.pulls[name]
    return isinstance(pull, BeforeTipPull) and any(
        isinstance(other, BeforeTipPull)
        and other.minutes_before_tip < pull.minutes_before_tip
        and other.is_due(game.starts_at, now, config.timezone)
        for other in config.pulls.values()
    )


def _run_pulls(engine: Engine, source: OddsSource, result: SourceResult, due: DuePulls, clock: Clock) -> None:
    try:
        check_budget(source)
    except BudgetReached as error:
        result.note = str(error)
        return
    result.pulls = [run_pull(engine, source, name, games, clock) for name, games in due.items()]


def run_pull(
    engine: Engine, source: OddsSource, name: str, games: list[ScheduledGame], clock: Clock
) -> PullResult:
    """Read the props of these games as one collector run, and save what changed."""
    provider, config = source.provider, source.config
    result = PullResult(name, games)
    requests = 0
    with engine.begin() as connection:
        source_id = store.source_id(connection, provider.key)
        run = store.start_run(connection, source_id, name, clock())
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
                # A free site can fail on one game and answer for the next. A source that charges stops.
                if error.fatal and not source.is_free:
                    break
                continue
            finally:
                if provider.usage:
                    result.credits_used += max(provider.usage.used - used_before, 0)
            # One transaction per game: a later failure must not lose prices already paid for.
            with engine.begin() as connection:
                result.prices += store.save_prices(
                    connection,
                    run=run,
                    source=source_id,
                    game=game,
                    quotes=quotes,
                    markets=config.markets,
                    books=config.books,
                    read_at=clock(),
                )
            if quotes:
                result.collected.append(game)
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
