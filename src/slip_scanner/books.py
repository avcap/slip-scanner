"""Every book's number for each app line, side by side. No I/O.

The fair books can pass a leg; the shown books cannot. Their numbers are here to be looked at and, through the
practice log, graded: the founder wants to see which of them are worth relying on. Founder, 2026-12-19.
"""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from slip_scanner.comparison.compare import AppChance, AppPrice, PropKey, plain
from slip_scanner.comparison.text import STAT_NAMES, minutes_old, seller
from slip_scanner.payouts import AppPayouts


@dataclass(frozen=True)
class BookEdge:
    book: str
    # What the side is worth over what it costs by this book's fair price, like 0.03 for 3%.
    edge: float
    minutes_old: int


@dataclass(frozen=True)
class Side:
    """One side of an app line, by every book that prices that line."""

    key: PropKey
    line: AppPrice
    side: str
    multiplier: Decimal | None
    edges: tuple[BookEdge, ...]

    @property
    def best(self) -> float:
        return max(edge.edge for edge in self.edges)

    def by(self, books: Sequence[str]) -> list[BookEdge]:
        """These books' numbers, in the order the books are given."""
        found = {edge.book: edge for edge in self.edges}
        return [found[book] for book in books if book in found]


def sides(by_book: Mapping[str, Sequence[AppChance]], payouts: AppPayouts, now: datetime) -> list[Side]:
    """Both sides of every line a book prices, the best number first."""
    lines: dict[int, AppChance] = {}
    edges: dict[tuple[int, str], list[BookEdge]] = {}
    for book, chances in by_book.items():
        for item in chances:
            lines.setdefault(item.line.row_id, item)
            for side, chance, multiplier in _offers(item):
                # An entry's payout is multiplied by its picks' multipliers, so a higher one needs less.
                needs = payouts.easiest.needs / float(1 if multiplier is None else multiplier)
                edge = BookEdge(book, chance / needs - 1, minutes_old(now, item.fair))
                edges.setdefault((item.line.row_id, side), []).append(edge)
    found = [
        Side(lines[row].key, lines[row].line, side, _multiplier(lines[row].line, side), tuple(numbers))
        for (row, side), numbers in edges.items()
    ]
    return sorted(found, key=lambda side: (-side.best, side.line.player, side.side))


def _offers(item: AppChance) -> list[tuple[str, float, Decimal | None]]:
    line = item.line
    offers = [("over", item.over, line.over_multiplier), ("under", item.under, line.under_multiplier)]
    if line.over_multiplier is None and line.under_multiplier is None:
        return offers
    # The app offers only the sides it gives a multiplier.
    return [offer for offer in offers if offer[2] is not None]


def _multiplier(line: AppPrice, side: str) -> Decimal | None:
    return line.over_multiplier if side == "over" else line.under_multiplier


def describe(
    found: Sequence[Side],
    *,
    fair_books: Sequence[str],
    shown_books: Sequence[str],
    minimum: float,
    app: str,
    timezone: ZoneInfo,
    top: int,
) -> Iterator[str]:
    fair_names = " and ".join(seller(book) for book in fair_books)
    yield f"EVERY BOOK'S NUMBER for {seller(app)}'s lines. Only {fair_names} can pass a leg."
    yield "The other books are shown only: a slip is still listed and checked with bet.sh."
    if not found:
        yield "No book prices any of the app's lines."
        return
    lines = {side.line.row_id: side for side in found}
    priced = Counter(edge.book for side in lines.values() for edge in side.edges)
    yield ""
    yield f"LINES EACH BOOK PRICES, on the app's own number, of the {len(lines)} that any book prices:"
    for book in (*fair_books, *shown_books):
        shown = "" if book in fair_books else " (shown only)"
        yield f"  {seller(book)}{shown}: {priced[book]}"
    alone = sum(1 for side in lines.values() if not side.by(fair_books))
    yield f"  Priced by a shown-only book and by neither of {fair_names}: {alone}"
    worth = [side for side in found if side.best >= minimum]
    by_fair = [side for side in worth if any(edge.edge >= minimum for edge in side.by(fair_books))]
    yield ""
    either = " or ".join(seller(book) for book in fair_books)
    yield (
        f"WORTH {minimum:.0%} OR MORE by some book: {len(worth)}. By {either}: {len(by_fair)}. "
        f"By shown-only books alone: {len(worth) - len(by_fair)}."
    )
    listed = found[: max(top, len(worth))]
    yield ""
    yield f"THE BEST {len(listed)}, by the best number any book gives:"
    for number, side in enumerate(listed, start=1):
        yield f"  {number}. " + _text(side, fair_books, shown_books, timezone)


def _text(side: Side, fair_books: Sequence[str], shown_books: Sequence[str], timezone: ZoneInfo) -> str:
    line = side.line
    assert line.game is not None  # Lines without a game are not compared.
    pick = f"{line.player} {side.side.upper()} {plain(line.line)} {STAT_NAMES[side.key.stat]}"
    if side.multiplier is not None:
        pick += f", pays {plain(side.multiplier)}x"
    teams = f"{line.game.away_team.split()[-1]} at {line.game.home_team.split()[-1]}"
    when = f"{line.game.starts_at.astimezone(timezone):%a %-I:%M %p}"
    fair = {edge.book: edge for edge in side.by(fair_books)}
    first = "; ".join(
        _number(fair[book]) if book in fair else f"{seller(book)} has no price on this line"
        for book in fair_books
    )
    shown = sorted(side.by(shown_books), key=lambda edge: edge.edge, reverse=True)
    others = "; ".join(_number(edge) for edge in shown) or "none prices this line"
    return f"{pick} ({teams}, {when}). {first}. Shown only: {others}."


def _number(edge: BookEdge) -> str:
    return f"{seller(edge.book)} {edge.edge:+.1%} ({edge.minutes_old} min old)"
