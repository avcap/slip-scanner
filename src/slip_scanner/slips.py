"""The rules every slip must pass before it is placed, and the best slips that pass. No I/O.

1. Every leg has the fair book's price on the same line, from this run's read. No estimates: a line without
   one cannot be a leg.
2. That price is at most `max_price_age_minutes` old.
3. Every leg is worth at least the minimum edge at the app's multiplier, against the app's easiest entry.
4. The whole slip is worth at least the minimum edge at the payout the app shows, with the legs' fair chances
   multiplied together.
5. The stake is at most a quarter Kelly stake, and at most 2% of the app balance.

A slip that breaks any of them is refused.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from itertools import combinations
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from slip_scanner.comparison.compare import AppChance, plain
from slip_scanner.comparison.picks import AppPick
from slip_scanner.comparison.text import STAT_NAMES
from slip_scanner.payouts import AppPayouts


class Strategy(BaseModel):
    """config/strategy.yaml."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_price_age_minutes: int = Field(ge=1)
    kelly_fraction: float = Field(gt=0, le=1)
    max_stake_share: float = Field(gt=0, le=1)

    @classmethod
    def load(cls, path: Path) -> "Strategy":
        return cls.model_validate(yaml.safe_load(path.read_text()))


@dataclass(frozen=True)
class Rules:
    minimum_edge: float
    max_price_age: timedelta
    kelly_fraction: float
    max_stake_share: float
    fair_book: str

    @classmethod
    def of(cls, strategy: Strategy, *, minimum_edge: float, fair_book: str) -> "Rules":
        return cls(
            minimum_edge,
            timedelta(minutes=strategy.max_price_age_minutes),
            strategy.kelly_fraction,
            strategy.max_stake_share,
            fair_book,
        )


@dataclass(frozen=True)
class Leg:
    pick: AppPick
    age: timedelta
    # Every broken rule but the price's age.
    faults: tuple[str, ...]
    max_age: timedelta

    @property
    def stale(self) -> bool:
        return self.age > self.max_age

    @property
    def worth_it(self) -> bool:
        """Passes every rule but the price's age, which a fresh read can fix."""
        return not self.faults

    @property
    def passed(self) -> bool:
        return not self.problems

    @property
    def problems(self) -> tuple[str, ...]:
        if not self.stale:
            return self.faults
        limit = round(self.max_age.total_seconds() / 60)
        return (*self.faults, f"the price is {self.minutes_old} min old, over the {limit} min limit")

    @property
    def minutes_old(self) -> int:
        return max(math.floor(self.age.total_seconds() / 60), 0)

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


def check_leg(pick: AppPick, now: datetime, rules: Rules) -> Leg:
    line = pick.item.line
    faults = []
    if line.multiplier(pick.side) is None and (
        line.over_multiplier is not None or line.under_multiplier is not None
    ):
        faults.append("the app does not offer this side")
    elif pick.edge is None:
        faults.append("the app's payouts are not in config/payouts.yaml")
    elif pick.edge < rules.minimum_edge:
        faults.append(f"worth {pick.edge:+.1%}, below the {rules.minimum_edge:.0%} minimum")
    return Leg(pick, now - pick.item.fair.priced_at, tuple(faults), rules.max_price_age)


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
        f"{text}: not on the app at that line now, or no {rules.fair_book} price for it" for text in missing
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
    """The most to stake: the smaller of a fraction of the Kelly stake and the cap. Zero without an edge."""
    if payout <= 1:
        return Decimal(0)
    kelly = (chance * payout - 1) / (payout - 1)
    share = max(min(kelly * rules.kelly_fraction, rules.max_stake_share), 0)
    return (balance * Decimal(str(share))).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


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
