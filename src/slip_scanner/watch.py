"""Read the fast apps every few seconds and the rest now and then, and say what moved and what is worth it.

An app pick is announced only when it reaches the cut-off twice, the second time with the fair book and the
app both read again.
"""

import time
from collections import Counter, defaultdict
from collections.abc import Callable, Container, Iterable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import Engine

from slip_scanner.collector.board import AppLine, BoardResult, PickemApp, pull_boards
from slip_scanner.collector.collect import Clock, OddsSource, SourceResult, collect_now, utc_now
from slip_scanner.collector.config import CollectorConfig
from slip_scanner.comparison import store, text
from slip_scanner.comparison.compare import AppPrice, BetKey, Comparison, plain
from slip_scanner.comparison.compare import compare as compare_prices
from slip_scanner.comparison.picks import AppPick, app_picks
from slip_scanner.comparison.prices import app_prices, book_prices
from slip_scanner.comparison.run import compare_run
from slip_scanner.matching import STATS
from slip_scanner.payouts import Payouts

# A site that fails this many times in a row is left alone.
MAX_FAILURES = 3


class WatchStopped(Exception):
    pass


class Watcher:
    def __init__(
        self,
        engine: Engine,
        sources: Sequence[OddsSource],
        apps: Sequence[PickemApp],
        config: CollectorConfig,
        payouts: Payouts,
        *,
        say: Callable[[str], None],
        clock: Clock = utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._engine = engine
        self._sources = list(sources)
        self._apps = list(apps)
        self._config = config
        self._stats = STATS[config.sport]
        self._payouts = payouts
        self._say = say
        self._clock = clock
        self._sleep = sleep
        self._boards: dict[str, BoardResult] = {}
        self._results: dict[str, SourceResult] = {}
        self._failures: Counter[str] = Counter()
        # What has been announced and is still worth it.
        self._bets: set[BetKey] = set()
        self._picks: dict[BetKey, str] = {}

    def run(self, until: datetime | None = None) -> None:
        settings = self._config.watch
        next_full = self._clock()
        while until is None or self._clock() < until:
            started = self._clock()
            if started >= next_full:
                self._read_everything()
                # Many games can take longer than that. The fast apps still get their turns in between.
                between = timedelta(seconds=settings.everything_every_seconds)
                rest = between - timedelta(seconds=settings.every_seconds)
                next_full = max(started + between, self._clock() + rest)
            else:
                self._read_boards([app for app in self._apps if app.key in settings.apps])
            self._check_app_picks()
            took = (self._clock() - started).total_seconds()
            # After a longer read, a whole wait: it ended with the apps.
            self._sleep(settings.every_seconds - (took if took < settings.every_seconds else 0))

    def _read_everything(self) -> None:
        self._read_books(self._sources)
        boards = self._read_boards(self._apps)
        report = compare_run(
            self._engine,
            self._sources,
            self._config,
            self._payouts,
            list(self._results.values()),
            boards,
            clock=self._clock,
        )
        for bet in report.flagged:
            if bet.key not in self._bets:
                self._announce(f"WORTH IT  {text.book_bet(bet, self._config.timezone)}")
        self._bets = {bet.key for bet in report.flagged}

    def _read_books(self, sources: Iterable[OddsSource]) -> None:
        for source in list(sources):
            key = source.provider.key
            result = collect_now(self._engine, source, clock=self._clock)
            self._results[key] = result
            errors = [result.error, *(error for pull in result.pulls for error in pull.errors)]
            if self._gave_up(key, next(filter(None, errors), None)):
                self._sources.remove(source)
                del self._results[key]
                if self._fair_source() is None:
                    raise WatchStopped(
                        f"{text.seller(key)} sets the fair price, so there is nothing to compare"
                    )

    def _read_boards(self, apps: Iterable[PickemApp]) -> list[BoardResult]:
        boards = []
        for app in list(apps):
            [board] = pull_boards(self._engine, [app], clock=self._clock)
            before = self._boards.pop(app.key, None)
            if self._gave_up(app.key, board.error):
                self._apps.remove(app)
            if board.error:
                continue
            self._boards[app.key] = board
            boards.append(board)
            if before:
                self._say_moves(before, board)
        return boards

    def _gave_up(self, name: str, error: str | None) -> bool:
        """Count failures in a row, and say so on the first and the last."""
        if error is None:
            self._failures[name] = 0
            return False
        self._failures[name] += 1
        if self._failures[name] == 1:
            self._announce(f"{text.seller(name)} could not be read: {error}")
        if self._failures[name] < MAX_FAILURES:
            return False
        self._announce(f"{text.seller(name)} failed {MAX_FAILURES} times in a row, so it is left alone now")
        return True

    def _say_moves(self, before: BoardResult, after: BoardResult) -> None:
        old, new = (_lines_by_prop(board.lines, self._stats) for board in (before, after))
        for prop in old.keys() & new.keys():
            gone, came = old[prop].keys() - new[prop].keys(), new[prop].keys() - old[prop].keys()
            if not gone or not came:
                continue
            lines = [new[prop][line] for line in came]
            compared = self._compare([BoardResult(after.app, lines, after.row_ids)])
            was, now = (" and ".join(map(plain, sorted(numbers))) for numbers in (gone, came))
            stat = text.STAT_NAMES[self._stats[lines[0].stat]]
            self._announce(
                f"MOVED     {text.seller(after.app)}: {lines[0].player} {stat} {was} -> {now}"
                f" ({self._fair_line(compared)})"
            )

    def _fair_line(self, compared: Comparison) -> str:
        fair = text.seller(self._config.comparison.fair_book)
        for item in compared.app_chances:
            return f"{fair} has {plain(item.fair.line)} too"
        # The sportsbooks' own mismatches are in this list too.
        for other in (item for item in compared.different_lines if isinstance(item.offer, AppPrice)):
            return f"{fair} has {' and '.join(plain(price.line) for price in other.fair)}"
        return f"no {fair} price"

    def _check_app_picks(self) -> None:
        worth = self._worth_it()
        if new := worth.keys() - self._picks.keys():
            fair = self._fair_source()
            assert fair is not None  # Losing it stops the watch.
            self._read_books([fair])
            sellers = {key.seller for key in new}
            self._read_boards([app for app in self._apps if app.key in sellers])
            again = self._worth_it()
            # What only turned up on the second look has to wait for its own.
            worth = {key: pick for key, pick in again.items() if key in worth}
        zone = self._config.timezone
        with self._engine.begin() as connection:
            # It can be gone before the next full read, which logs every pick.
            store.log_picks(connection, [pick for key, pick in worth.items() if key not in self._picks])
        for key, pick in worth.items():
            if key not in self._picks:
                payouts = self._payouts[key.seller]
                described = text.app_pick(pick, payouts, zone).strip()
                age = text.minutes_old(self._clock(), pick.item.fair)
                label = "WORTH IT " if payouts.verified else "UNCHECKED"
                unchecked = "" if payouts.verified else " [only if its payouts are right]"
                self._announce(
                    f"{label} {text.seller(key.seller)}: {described},"
                    f" {text.seller(pick.item.fair.seller)}'s price {age} min old{unchecked}"
                )
                self._picks[key] = described
        for key in self._picks.keys() - worth.keys():
            self._announce(f"GONE      {text.seller(key.seller)}: {self._picks.pop(key)}")

    def _worth_it(self) -> dict[BetKey, AppPick]:
        picks = app_picks(self._compare(self._boards.values()).app_chances, self._payouts)
        minimum = self._config.comparison.minimum_value
        return {pick.key: pick for pick in picks if pick.edge is not None and pick.edge >= minimum}

    def _compare(self, boards: Iterable[BoardResult]) -> Comparison:
        return compare_prices(
            book_prices(self._results.values()),
            app_prices(boards),
            sport=self._config.sport,
            fair_book=self._config.comparison.fair_book,
            timezone=self._config.timezone,
        )

    def _fair_source(self) -> OddsSource | None:
        fair = self._config.comparison.fair_book
        return next((source for source in self._sources if fair in source.config.books), None)

    def _announce(self, message: str) -> None:
        self._say(f"{self._clock().astimezone(self._config.timezone):%-I:%M:%S %p}  {message}")


def _lines_by_prop(
    lines: Iterable[AppLine], stats: Container[str]
) -> dict[tuple[str, str, str], dict[Decimal, AppLine]]:
    """The lines of the compared stats, by game, player and stat."""
    props: dict[tuple[str, str, str], dict[Decimal, AppLine]] = defaultdict(dict)
    for line in lines:
        if line.game and line.stat in stats:
            props[line.game.external_id, line.player, line.stat][line.line] = line
    return props
