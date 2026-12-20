"""The rules every slip must pass before it is placed, and the best slips that pass. No I/O.

1. Every leg has a fair book's price on the same line, from this run's read. The fair books are in
   config/strategy.yaml. No estimates: a line none of them prices cannot be a leg.
2. Only a price at most `max_price_age_minutes` old counts.
3. A leg passes when it is worth at least the minimum edge at the app's multiplier, against the app's easiest
   entry, by any fair book's price that counts. The leg says which books passed it.
4. The whole slip is worth at least the minimum edge at the payout the app shows, with the legs' fair chances
   multiplied together. A leg's chance is the lowest of the books that passed it.
5. The stake is at most a quarter Kelly stake, at most 2% of the app balance, and at most `max_stake` dollars.

A slip that breaks any of them is refused.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from itertools import combinations
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from slip_scanner.comparison.compare import AppChance, plain
from slip_scanner.comparison.picks import AppPick
from slip_scanner.comparison.text import SELLERS, STAT_NAMES
from slip_scanner.payouts import AppPayouts


class Strategy(BaseModel):
    """config/strategy.yaml."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_price_age_minutes: int = Field(ge=1)
    synced_within_seconds: int = Field(ge=1)
    kelly_fraction: float = Field(gt=0, le=1)
    max_stake_share: float = Field(gt=0, le=1)
    max_stake: Decimal = Field(gt=0)
    fair_books: tuple[str, ...] = Field(min_length=1)
    # Books whose number is shown beside the fair books' and logged, and that never pass a leg.
    shown_books: tuple[str, ...] = ()
    # By sport: how long `slip --keep-watching` keeps scanning.
    watch_minutes: dict[str, int]
    watch_every_minutes: int = Field(ge=1)

    @classmethod
    def load(cls, path: Path) -> "Strategy":
        return cls.model_validate(yaml.safe_load(path.read_text()))


@dataclass(frozen=True)
class Rules:
    minimum_edge: float
    max_price_age: timedelta
    kelly_fraction: float
    max_stake_share: float
    max_stake: Decimal
    fair_books: tuple[str, ...]

    @classmethod
    def of(cls, strategy: Strategy, *, minimum_edge: float) -> "Rules":
        return cls(
            minimum_edge,
            timedelta(minutes=strategy.max_price_age_minutes),
            strategy.kelly_fraction,
            strategy.max_stake_share,
            strategy.max_stake,
            strategy.fair_books,
        )

    @property
    def fair_names(self) -> str:
        return " or ".join(SELLERS.get(book, book) for book in self.fair_books)


@dataclass(frozen=True)
class BookView:
    """One fair book's rating of a leg."""

    book: str
    pick: AppPick
    age: timedelta
    # The broken rule other than the price's age, if any.
    fault: str | None
    max_age: timedelta

    @property
    def stale(self) -> bool:
        return self.age > self.max_age

    @property
    def worth_it(self) -> bool:
        return self.fault is None

    @property
    def passed(self) -> bool:
        return self.worth_it and not self.stale

    @property
    def minutes_old(self) -> int:
        return max(math.floor(self.age.total_seconds() / 60), 0)

    @property
    def name(self) -> str:
        return SELLERS.get(self.book, self.book)

    @property
    def text(self) -> str:
        """Like "Pinnacle +3.4% (chance 56.1%, 12 min old, too old to count)"."""
        edge = f"{self.pick.edge:+.1%}" if self.pick.edge is not None else "no edge"
        old = ", too old to count" if self.stale else ""
        return f"{self.name} {edge} (chance {self.pick.chance:.1%}, {self.minutes_old} min old{old})"


@dataclass(frozen=True)
class Leg:
    """One side of an app line, as each fair book that prices it rates it. At least one does."""

    views: tuple[BookView, ...]

    @property
    def passed_by(self) -> tuple[str, ...]:
        """The books whose price counts and makes the leg worth it."""
        return tuple(view.book for view in self.views if view.passed)

    @property
    def passed(self) -> bool:
        return bool(self.passed_by)

    @property
    def worth_it(self) -> bool:
        """Some book makes it worth it, whether or not that price is still fresh."""
        return any(view.worth_it for view in self.views)

    @property
    def stale(self) -> bool:
        """Worth it, but only by prices that are too old: a fresh read can fix that."""
        return self.worth_it and not self.passed

    @property
    def view(self) -> BookView:
        """The rating the slip is built on: the lowest chance of the books that passed it.

        A leg nothing passed shows the lowest chance of the books that find it worth it, or else the best.
        """
        for group in (
            [view for view in self.views if view.passed],
            [view for view in self.views if view.worth_it],
        ):
            if group:
                return min(group, key=lambda view: view.pick.chance)
        return max(self.views, key=lambda view: view.pick.chance)

    @property
    def pick(self) -> AppPick:
        return self.view.pick

    @property
    def passed_text(self) -> str:
        """Like "passed by Pinnacle and FanDuel"."""
        names = [view.name for view in self.views if view.passed]
        return f"passed by {' and '.join(names)}" if names else "not passed"

    @property
    def problems(self) -> tuple[str, ...]:
        if self.passed:
            return ()
        reasons = []
        for view in self.views:
            if view.fault:
                reasons.append(f"{view.name}: {view.fault}")
            else:
                limit = round(view.max_age.total_seconds() / 60)
                reasons.append(
                    f"{view.name}: worth {view.pick.edge:+.1%}, but its price is {view.minutes_old} min old, "
                    f"over the {limit} min limit"
                )
        return ("no fair book passes it. " + "; ".join(reasons),)

    @property
    def text(self) -> str:
        return leg_text(self.pick)


@dataclass(frozen=True)
class SlipCheck:
    legs: tuple[Leg, ...]
    payout: float
    chance: float
    stake_limit: Decimal
    stake: Decimal | None
    problems: tuple[str, ...]

    @property
    def edge(self) -> float:
        return self.chance * self.payout - 1

    @property
    def passed(self) -> bool:
        return not self.problems

    @property
    def same_game(self) -> bool:
        games = [leg.pick.item.key.game for leg in self.legs]
        return len(set(games)) < len(games)


@dataclass(frozen=True)
class Suggestion:
    legs: tuple[Leg, ...]
    entry: str
    # From the app's multipliers and config/payouts.yaml. The app can show less.
    payout: float

    @property
    def chance(self) -> float:
        return math.prod(leg.pick.chance for leg in self.legs)

    @property
    def edge(self) -> float:
        return self.chance * self.payout - 1

    @property
    def same_game(self) -> bool:
        games = [leg.pick.item.key.game for leg in self.legs]
        return len(set(games)) < len(games)


def pick_for(item: AppChance, side: str, payouts: AppPayouts | None) -> AppPick:
    """This side of an app line, rated the way the comparison rates the better side."""
    multiplier = item.line.multiplier(side)
    chance = item.over if side == "over" else item.under
    needs = payouts.easiest.needs / float(1 if multiplier is None else multiplier) if payouts else None
    return AppPick(item, side, chance, multiplier, needs)


def check_leg(picks: Mapping[str, AppPick], now: datetime, rules: Rules) -> Leg:
    """`picks` is this side of the line as each fair book that prices it rates it, by book."""
    views = []
    for book in rules.fair_books:
        if (pick := picks.get(book)) is None:
            continue
        line = pick.item.line
        fault = None
        if line.multiplier(pick.side) is None and (
            line.over_multiplier is not None or line.under_multiplier is not None
        ):
            fault = "the app does not offer this side"
        elif pick.edge is None:
            fault = "the app's payouts are not in config/payouts.yaml"
        elif pick.edge < rules.minimum_edge:
            fault = f"worth {pick.edge:+.1%}, below the {rules.minimum_edge:.0%} minimum"
        views.append(BookView(book, pick, now - pick.item.fair.priced_at, fault, rules.max_price_age))
    if not views:
        raise ValueError("a leg needs a fair book's price")
    return Leg(tuple(views))


def check_slip(
    legs: Sequence[Leg],
    *,
    payout: float,
    balance: Decimal,
    stake: Decimal | None,
    rules: Rules,
    missing: Iterable[str] = (),
) -> SlipCheck:
    """`missing` describes the legs that could not be found in this read. Each one fails the slip."""
    missing = list(missing)
    problems = [
        f"{text}: not on the app at that line now, or no {rules.fair_names} price for it" for text in missing
    ]
    for number, leg in enumerate(legs, 1):
        problems += [f"leg {number}, {leg.text}: {problem}" for problem in leg.problems]
    if len(legs) + len(missing) < 2:
        problems.append("a slip needs at least 2 legs")
    players = [(leg.pick.item.key.game, leg.pick.item.key.player) for leg in legs]
    if len(set(players)) < len(players):
        problems.append("the same player is in it twice")
    chance = math.prod(leg.pick.chance for leg in legs) if legs else 0.0
    edge = chance * payout - 1
    if edge < rules.minimum_edge:
        problems.append(
            f"the slip is worth {edge:+.1%} at {payout:g}x, below the {rules.minimum_edge:.0%} minimum"
        )
    limit = stake_limit(chance, payout, balance, rules)
    if stake is not None and stake > limit:
        problems.append(f"a ${stake:.2f} stake is over the ${limit:.2f} limit for this slip")
    return SlipCheck(tuple(legs), payout, chance, limit, stake, tuple(problems))


def stake_limit(chance: float, payout: float, balance: Decimal, rules: Rules) -> Decimal:
    """The most to stake: the smallest of the Kelly fraction and the two caps. Zero without an edge."""
    if payout <= 1:
        return Decimal(0)
    kelly = (chance * payout - 1) / (payout - 1)
    share = max(min(kelly * rules.kelly_fraction, rules.max_stake_share), 0)
    return min(balance * Decimal(str(share)), rules.max_stake).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def best_slips(legs: Sequence[Leg], payouts: AppPayouts, *, top: int = 3) -> list[Suggestion]:
    """The best all-or-nothing slips of the legs worth it, for each size the app pays, best first."""
    worth = [leg for leg in legs if leg.worth_it]
    suggestions: list[Suggestion] = []
    for entry in payouts.entries:
        if list(entry.pays) != [entry.picks]:
            continue
        sized = []
        for combo in combinations(worth, entry.picks):
            if len({(leg.pick.item.key.game, leg.pick.item.key.player) for leg in combo}) < entry.picks:
                continue
            multipliers = math.prod(
                float(1 if leg.pick.multiplier is None else leg.pick.multiplier) for leg in combo
            )
            sized.append(Suggestion(combo, entry.name, entry.pays[entry.picks] * multipliers))
        sized.sort(key=lambda suggestion: suggestion.edge, reverse=True)
        suggestions += sized[:top]
    return sorted(suggestions, key=lambda suggestion: suggestion.edge, reverse=True)


def leg_text(pick: AppPick) -> str:
    line = pick.item.line
    return f"{line.player} {pick.side.upper()} {plain(line.line)} {STAT_NAMES[pick.item.key.stat]}"
