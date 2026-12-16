"""Slip payouts, hit distribution and expected value.

Everything here assumes independent legs. Callers must flag correlated legs before using it.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

_BISECTION_STEPS = 200


@dataclass(frozen=True)
class PayoutSchedule:
    """Multiplier by number of legs hit. Hit counts that are not listed pay nothing.

    A multiplier is the total returned per 1 staked, stake included.
    """

    legs: int
    multipliers: Mapping[int, float]

    def __post_init__(self) -> None:
        if self.legs < 1:
            raise ValueError(f"legs must be at least 1, got {self.legs}")
        for hits, multiplier in self.multipliers.items():
            if not 0 <= hits <= self.legs:
                raise ValueError(f"hit count {hits} is outside 0..{self.legs}")
            if multiplier < 0:
                raise ValueError(f"multiplier for {hits} hits is negative: {multiplier}")
        object.__setattr__(self, "multipliers", MappingProxyType(dict(self.multipliers)))

    @classmethod
    def all_or_nothing(cls, legs: int, multiplier: float) -> "PayoutSchedule":
        return cls(legs=legs, multipliers={legs: multiplier})

    def multiplier(self, hits: int) -> float:
        return self.multipliers.get(hits, 0.0)


def break_even_probability(multiplier: float, legs: int) -> float:
    """Per-leg probability at which an all-or-nothing slip has zero EV: (1/M)^(1/n)."""
    if legs < 1:
        raise ValueError(f"legs must be at least 1, got {legs}")
    if multiplier < 1:
        raise ValueError(f"multiplier must be at least 1, got {multiplier}")
    return math.pow(1 / multiplier, 1 / legs)


def flex_break_even_probability(schedule: PayoutSchedule) -> float:
    """Probability at which a slip of equally likely legs has zero EV, from the Poisson-binomial EV."""
    payouts = [schedule.multiplier(hits) for hits in range(schedule.legs + 1)]
    if payouts != sorted(payouts):
        raise ValueError("multipliers must not fall as more legs hit")
    if payouts[0] >= 1:
        return 0.0
    if payouts[-1] < 1:
        raise ValueError("this schedule loses money even when every leg hits")
    low, high = 0.0, 1.0
    for _ in range(_BISECTION_STEPS):
        mid = (low + high) / 2
        if mid in (low, high):
            break
        if expected_value([mid] * schedule.legs, schedule) < 0:
            low = mid
        else:
            high = mid
    return high


def hit_distribution(probabilities: Sequence[float]) -> list[float]:
    """Poisson-binomial distribution: element k is P(exactly k legs hit)."""
    distribution = [1.0]
    for p in probabilities:
        if not 0 <= p <= 1:
            raise ValueError(f"probability is outside [0, 1]: {p}")
        following = [0.0] * (len(distribution) + 1)
        for hits, mass in enumerate(distribution):
            following[hits] += mass * (1 - p)
            following[hits + 1] += mass * p
        distribution = following
    return distribution


def outcomes(probabilities: Sequence[float], schedule: PayoutSchedule) -> list[tuple[float, float]]:
    """(probability, multiplier) for each possible number of hits."""
    if len(probabilities) != schedule.legs:
        raise ValueError(f"{len(probabilities)} probabilities for a {schedule.legs}-leg schedule")
    return [(mass, schedule.multiplier(hits)) for hits, mass in enumerate(hit_distribution(probabilities))]


def expected_value(probabilities: Sequence[float], schedule: PayoutSchedule) -> float:
    """Net expected profit per 1 staked."""
    return sum(mass * multiplier for mass, multiplier in outcomes(probabilities, schedule)) - 1
