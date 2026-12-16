"""Margin removal for two-sided markets."""

from enum import StrEnum

from slip_scanner.pricing.odds import american_to_implied

_BISECTION_STEPS = 200


class DevigMethod(StrEnum):
    MULTIPLICATIVE = "multiplicative"
    POWER = "power"


def devig(over_american: int, under_american: int, method: DevigMethod) -> tuple[float, float]:
    """Fair (over, under) probabilities, summing to 1."""
    over = american_to_implied(over_american)
    under = american_to_implied(under_american)
    match method:
        case DevigMethod.MULTIPLICATIVE:
            fair_over = over / (over + under)
        case DevigMethod.POWER:
            fair_over = over ** _power_exponent(over, under)
        case _:
            raise ValueError(f"Unknown devig method: {method!r}")
    return fair_over, 1 - fair_over


def _power_exponent(over: float, under: float) -> float:
    """Solve over**k + under**k == 1 for k.

    The sum falls strictly from 2 at k=0 towards 0, so the root is unique. k > 1 removes a margin;
    k < 1 covers the rare market priced below 100%.
    """
    low, high = 0.0, 1.0
    while over**high + under**high > 1:
        low, high = high, high * 2
    for _ in range(_BISECTION_STEPS):
        mid = (low + high) / 2
        if mid in (low, high):
            break
        if over**mid + under**mid > 1:
            low = mid
        else:
            high = mid
    return (low + high) / 2
