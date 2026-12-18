"""Compare every price of one run with the fair book's price for the same bet. No I/O.

The rules, approved on 2026-12-17:

1. A bet's value uses the lower of the two devig methods' probabilities.
2. A value is only given when both books have the same line. Other lines are listed.
3. Players are the same when their names are equal apart from accents, punctuation, capitals and endings, in
   the same game. Names without a match are listed, never guessed.
4. Only prices from one run are compared. The caller chooses the run, and reads both books again before it
   flags a bet.

Pick'em app lines get a probability but no value: a pick only pays as part of an entry.
"""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import NamedTuple, Protocol
from zoneinfo import ZoneInfo

from slip_scanner.matching import STATS, GameKey, game_key, player_key, surname_key
from slip_scanner.pricing.devig import DevigMethod, devig
from slip_scanner.pricing.odds import american_to_decimal

SIDES = ("over", "under")


@dataclass(frozen=True)
class Game:
    home_team: str
    away_team: str
    starts_at: datetime


class Line(Protocol):
    """What a book's price and an app's line have in common."""

    @property
    def source(self) -> str: ...
    @property
    def seller(self) -> str: ...
    @property
    def game(self) -> Game | None: ...
    @property
    def player(self) -> str: ...
    @property
    def stat(self) -> str: ...
    @property
    def line(self) -> Decimal: ...


@dataclass(frozen=True)
class BookPrice:
    """One sportsbook price. `seller` is the book; `source` is where its price was read."""

    # The saved row that holds this price, from the moment the price was first seen.
    snapshot_id: int
    snapshot_at: datetime
    read_at: datetime
    # When the source says the price was current, or else when it was read.
    priced_at: datetime
    source: str
    seller: str
    seller_name: str
    game: Game
    player: str
    stat: str
    line: Decimal
    over: int | None
    under: int | None

    def price(self, side: str) -> int | None:
        return self.over if side == "over" else self.under


@dataclass(frozen=True)
class AppPrice:
    """One pick'em app line. `seller` and `source` are both the app."""

    # The saved row that holds this line, from the moment it was first seen like this.
    row_id: int
    source: str
    game: Game | None
    player: str
    stat: str
    line: Decimal
    over_multiplier: Decimal | None
    under_multiplier: Decimal | None

    @property
    def seller(self) -> str:
        return self.source

    def multiplier(self, side: str) -> Decimal | None:
        return self.over_multiplier if side == "over" else self.under_multiplier


class PropKey(NamedTuple):
    game: GameKey
    player: str
    stat: str


class BetKey(NamedTuple):
    prop: PropKey
    seller: str
    line: Decimal
    side: str


@dataclass(frozen=True)
class RatedBet:
    key: BetKey
    price: BookPrice
    fair: BookPrice
    fair_multiplicative: float
    fair_power: float

    @property
    def side(self) -> str:
        return self.key.side

    @property
    def odds(self) -> int:
        odds = self.price.price(self.side)
        assert odds is not None  # Only priced sides are rated.
        return odds

    @property
    def probability(self) -> float:
        return min(self.fair_multiplicative, self.fair_power)

    @property
    def value(self) -> float:
        """Net EV per 1 staked."""
        return self.probability * american_to_decimal(self.odds) - 1


@dataclass(frozen=True)
class AppChance:
    """The fair probability of the over and the under of an app line, by each method."""

    key: PropKey
    line: AppPrice
    fair: BookPrice
    multiplicative: tuple[float, float]
    power: tuple[float, float]

    @property
    def over(self) -> float:
        """By the lower of the two methods, like `under`."""
        return min(self.multiplicative[0], self.power[0])

    @property
    def under(self) -> float:
        return min(self.multiplicative[1], self.power[1])


@dataclass(frozen=True)
class DifferentLine:
    key: PropKey
    offer: BookPrice | AppPrice
    fair: tuple[BookPrice, ...]


@dataclass(frozen=True)
class UnmatchedName:
    """A name with no equal at the fair book, and the fair book's names that share its surname."""

    seller: str
    player: str
    game: Game
    similar: tuple[str, ...]


@dataclass(frozen=True)
class AmbiguousName:
    """Two spellings from one source in one game that would count as the same player."""

    source: str
    players: tuple[str, ...]
    game: Game


@dataclass
class Comparison:
    rated: list[RatedBet] = field(default_factory=list)
    app_chances: list[AppChance] = field(default_factory=list)
    different_lines: list[DifferentLine] = field(default_factory=list)
    unmatched: list[UnmatchedName] = field(default_factory=list)
    ambiguous: list[AmbiguousName] = field(default_factory=list)
    # Games that a book or app has, but the fair book did not give a price for in this run.
    games_without_fair_price: list[Game] = field(default_factory=list)
    # Matched players whose stat the fair book does not price on both sides.
    stats_without_fair_price: int = 0


def compare(
    prices: Iterable[BookPrice],
    app_lines: Iterable[AppPrice],
    *,
    sport: str,
    fair_book: str,
    timezone: ZoneInfo,
) -> Comparison:
    result = Comparison()
    stats = STATS[sport]

    def key(line: Line) -> PropKey | None:
        stat = stats.get(line.stat)
        if stat is None or line.game is None:
            return None
        game = game_key(line.game.home_team, line.game.away_team, line.game.starts_at, timezone)
        return PropKey(game, player_key(line.player), stat)

    book_props = _by_prop(list(prices), key, result)
    app_props = _by_prop(list(app_lines), key, result)

    fair_props: dict[PropKey, list[BookPrice]] = {}
    fair_names: dict[GameKey, dict[str, str]] = defaultdict(dict)
    offers: dict[tuple[PropKey, str], Sequence[BookPrice | AppPrice]] = dict(app_props)
    for (prop, seller), lines in book_props.items():
        newest = _newest_read(lines)
        if seller != fair_book:
            offers[prop, seller] = newest
            continue
        fair_names[prop.game][prop.player] = newest[0].player
        if two_sided := [line for line in newest if line.over is not None and line.under is not None]:
            fair_props[prop] = two_sided

    missing_games: dict[GameKey, Game] = {}
    missing_names: dict[tuple[GameKey, str, str], UnmatchedName] = {}
    for (prop, seller), offered_lines in offers.items():
        offered = offered_lines[0]
        assert offered.game is not None  # Lines without a game have no key.
        if fair_lines := fair_props.get(prop, []):
            for line in offered_lines:
                _compare_line(prop, line, fair_lines, result)
        elif prop.game not in fair_names:
            missing_games.setdefault(prop.game, offered.game)
        elif prop.player in fair_names[prop.game]:
            result.stats_without_fair_price += 1
        else:
            surname = surname_key(offered.player)
            similar = tuple(
                sorted(name for name in fair_names[prop.game].values() if surname_key(name) == surname)
            )
            missing_names.setdefault(
                (prop.game, seller, prop.player),
                UnmatchedName(seller, offered.player, offered.game, similar),
            )
    result.games_without_fair_price = list(missing_games.values())
    result.unmatched = list(missing_names.values())
    result.rated.sort(key=lambda bet: bet.value, reverse=True)
    return result


def plain(line: Decimal) -> str:
    """A line as people write it: 10.5 or 7, never 10.50 or 7.00."""
    return f"{line.normalize():f}"


def _by_prop[T: Line](
    lines: Collection[T], key: Callable[[Line], PropKey | None], result: Comparison
) -> dict[tuple[PropKey, str], list[T]]:
    """Group lines by prop and seller, without names that could be two players."""
    keyed = [(prop, line) for line in lines if (prop := key(line))]
    spellings: dict[tuple[str, GameKey, str], dict[str, Game]] = defaultdict(dict)
    for prop, line in keyed:
        assert line.game is not None  # Lines without a game have no key.
        spellings[line.source, prop.game, prop.player][line.player] = line.game
    unclear = {name: games for name, games in spellings.items() if len(games) > 1}
    for (source, _, _), games in unclear.items():
        result.ambiguous.append(AmbiguousName(source, tuple(sorted(games)), next(iter(games.values()))))
    grouped: dict[tuple[PropKey, str], list[T]] = defaultdict(list)
    for prop, line in keyed:
        if (line.source, prop.game, prop.player) not in unclear:
            grouped[prop, line.seller].append(line)
    return grouped


def _newest_read(lines: Sequence[BookPrice]) -> list[BookPrice]:
    """One book can be read from two places, or twice in one run. Keep the read with the newest price."""
    newest = max(lines, key=lambda line: (line.priced_at, line.read_at))
    return [line for line in lines if (line.source, line.read_at) == (newest.source, newest.read_at)]


def _compare_line(
    prop: PropKey, offer: BookPrice | AppPrice, fair_lines: Sequence[BookPrice], result: Comparison
) -> None:
    fair = next((line for line in fair_lines if line.line == offer.line), None)
    if fair is None:
        result.different_lines.append(DifferentLine(prop, offer, tuple(fair_lines)))
        return
    assert fair.over is not None and fair.under is not None  # The fair book's lines are two-sided.
    multiplicative = devig(fair.over, fair.under, DevigMethod.MULTIPLICATIVE)
    power = devig(fair.over, fair.under, DevigMethod.POWER)
    if isinstance(offer, AppPrice):
        result.app_chances.append(AppChance(prop, offer, fair, multiplicative, power))
        return
    for index, side in enumerate(SIDES):
        if offer.price(side) is not None:
            result.rated.append(
                RatedBet(
                    BetKey(prop, offer.seller, offer.line, side),
                    offer,
                    fair,
                    multiplicative[index],
                    power[index],
                )
            )
