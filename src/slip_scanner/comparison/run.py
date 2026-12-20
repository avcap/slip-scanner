"""Rate the bets of one run, look again at the ones worth flagging, and log every rating and app pick."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import Engine

from slip_scanner.collector.board import BoardResult
from slip_scanner.collector.collect import (
    EVERY_GAME,
    Clock,
    OddsSource,
    SourceResult,
    run_pull,
    utc_now,
)
from slip_scanner.collector.config import CollectorConfig
from slip_scanner.collector.provider import ProviderError
from slip_scanner.comparison import store
from slip_scanner.comparison.compare import AppChance, BetKey, Comparison, RatedBet, compare, plain
from slip_scanner.comparison.picks import app_picks
from slip_scanner.comparison.prices import app_prices, book_prices
from slip_scanner.matching import game_key
from slip_scanner.payouts import Payouts

RECHECK_PULL = "recheck"


@dataclass(frozen=True)
class DroppedBet:
    """A bet that reached the cut-off on the first look only."""

    bet: RatedBet
    reason: str


@dataclass
class ComparisonReport:
    # The first look.
    comparison: Comparison
    # Every rated bet at its newest price, without the ones the second look could not find.
    current: list[RatedBet] = field(default_factory=list)
    flagged: list[RatedBet] = field(default_factory=list)
    dropped: list[DroppedBet] = field(default_factory=list)
    logged: int = 0
    logged_picks: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class AppLineRatings:
    by_book: dict[str, list[AppChance]] = field(default_factory=dict)
    # How many of them were new to the practice log.
    logged: int = 0


def compare_run(
    engine: Engine,
    sources: Sequence[OddsSource],
    config: CollectorConfig,
    payouts: Payouts,
    results: Sequence[SourceResult],
    boards: Sequence[BoardResult],
    *,
    spend_credits: bool = False,
    until: datetime | None = None,
    also_rate_by: Sequence[str] = (),
    clock: Clock = utc_now,
) -> ComparisonReport:
    """Compare the prices that were just read, whether or not they had changed.

    `until` leaves out the app lines of games that start later, when the books were not read for them.

    The second look is free, unless `spend_credits` allows a source that charges, for the books that no free
    source has. When every source charges and none may be spent, there is no second look: no bet is flagged.

    `also_rate_by` names more books whose fair prices rate the app lines for the practice log, each by itself.
    """
    minimum = config.comparison.minimum_value
    first = _compare(config, results, boards, until)
    report = ComparisonReport(first, current=first.rated)
    with engine.begin() as connection:
        report.logged = store.log_ratings(connection, report.comparison.rated, minimum_value=minimum)
        report.logged_picks = store.log_picks(connection, app_picks(first.app_chances, payouts))
    others = [book for book in also_rate_by if book != config.comparison.fair_book]
    if others:
        rated = rate_app_lines(engine, config, payouts, results, boards, others, until=until)
        report.logged_picks += rated.logged
    candidates = [bet for bet in report.comparison.rated if bet.value >= minimum]
    if not candidates:
        return report

    usable = [source for source in sources if source.is_free or spend_credits]
    if not usable:
        # Every source charges and nothing may be spent: no second look, so nothing is flagged.
        return report
    again = _look_again(engine, usable, config, candidates, clock)
    report.errors = [
        error
        for result in again
        for error in [
            *([result.error] if result.error else []),
            *(e for pull in result.pulls for e in pull.errors),
        ]
    ]
    second = _compare(config, again, ())
    ratings = {bet.key: bet for bet in second.rated}
    for candidate in candidates:
        bet = ratings.get(candidate.key)
        if bet and bet.value >= minimum:
            report.flagged.append(bet)
        else:
            report.dropped.append(DroppedBet(candidate, _reason(candidate.key, bet, second, report.errors)))
    report.flagged.sort(key=lambda bet: bet.value, reverse=True)
    # A bet that is gone takes the other side of its line with it.
    gone = {key[:3] for key in {candidate.key for candidate in candidates} - set(ratings)}
    report.current = [
        ratings.get(bet.key, bet) for bet in first.rated if bet.key in ratings or bet.key[:3] not in gone
    ]
    with engine.begin() as connection:
        report.logged += store.log_ratings(connection, second.rated, minimum_value=minimum)
        store.mark_flagged(connection, report.flagged, minimum_value=minimum)
    return report


def rate_app_lines(
    engine: Engine,
    config: CollectorConfig,
    payouts: Payouts,
    results: Sequence[SourceResult],
    boards: Sequence[BoardResult],
    fair_books: Sequence[str],
    *,
    until: datetime | None = None,
    synced_books: Collection[str] = (),
) -> "AppLineRatings":
    """The app lines that were just read, by each of these books' fair prices by itself.

    Each book's better side of each line goes to the practice log as an app pick, which keeps the book.
    `synced_books` were read the moment another book put out a new price: their picks are a series of
    their own.
    """
    prices = book_prices(results)
    lines = app_prices(boards, until)
    rated = AppLineRatings()
    for book in fair_books:
        own = [price for price in prices if price.seller == book]
        rated.by_book[book] = compare(
            own, lines, sport=config.sport, fair_book=book, timezone=config.timezone
        ).app_chances
    with engine.begin() as connection:
        for book, chances in rated.by_book.items():
            series = "synced" if book in synced_books else "normal"
            rated.logged += store.log_picks(connection, app_picks(chances, payouts), series=series)
    return rated


def _compare(
    config: CollectorConfig,
    results: Sequence[SourceResult],
    boards: Sequence[BoardResult],
    until: datetime | None = None,
) -> Comparison:
    return compare(
        book_prices(results),
        app_prices(boards, until),
        sport=config.sport,
        fair_book=config.comparison.fair_book,
        timezone=config.timezone,
    )


def _look_again(
    engine: Engine,
    sources: Sequence[OddsSource],
    config: CollectorConfig,
    candidates: Sequence[RatedBet],
    clock: Clock,
) -> list[SourceResult]:
    """Read the candidates' games again, from the fair book and from each book that offers one."""
    results = []
    for book in dict.fromkeys([config.comparison.fair_book, *(bet.key.seller for bet in candidates)]):
        bets = [bet for bet in candidates if book in (config.comparison.fair_book, bet.key.seller)]
        offering = [item for item in sources if book in item.config.books]
        source = min(offering, key=lambda item: not item.is_free, default=None)
        if source is None:
            results.append(SourceResult(book, error=f"{book} cannot be read again for free"))
            continue
        result = SourceResult(source.provider.key)
        results.append(result)
        games = {bet.key.prop.game for bet in bets}
        stats = {bet.key.prop.stat for bet in bets}
        now = clock()
        try:
            due = [
                game
                for game in source.provider.games(now, now + EVERY_GAME)
                if game_key(game.home_team, game.away_team, game.starts_at, config.timezone) in games
            ]
        except ProviderError as error:
            result.error = f"{book} could not be read again: {error}"
            continue
        markets = tuple(market for market in source.config.markets if market in stats)
        narrowed = OddsSource(source.provider, source.config.model_copy(update={"markets": markets}))
        result.pulls.append(run_pull(engine, narrowed, RECHECK_PULL, due, clock))
    return results


def _reason(key: BetKey, bet: RatedBet | None, second: Comparison, errors: Sequence[str]) -> str:
    if bet:
        return f"now worth {bet.value:+.1%}"
    for item in second.different_lines:
        if (item.key, item.offer.seller) == (key.prop, key.seller):
            offer, fair = plain(item.offer.line), plain(item.fair[0].line)
            return f"the lines no longer match: {offer}, and {fair} at the fair book"
    return "could not be read again" if errors else "no longer offered"
