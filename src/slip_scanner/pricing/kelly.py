"""Stake sizing."""

from collections.abc import Sequence

from slip_scanner.pricing.slips import PayoutSchedule, outcomes

KELLY_MULTIPLIER = 0.25
MAX_STAKE_FRACTION = 0.02

_BISECTION_STEPS = 200


def full_kelly(probabilities: Sequence[float], schedule: PayoutSchedule) -> float:
    """Bankroll fraction that maximises expected log growth, 0 when the slip has no edge.

    A flex slip has more than two outcomes, so there is no closed form. Expected log growth is concave in
    the stake, which makes its slope's zero crossing the optimum. For an all-or-nothing slip this equals
    (pM - 1) / (M - 1).
    """
    bets = [(mass, multiplier - 1) for mass, multiplier in outcomes(probabilities, schedule) if mass > 0]

    def growth_slope(fraction: float) -> float:
        return sum(mass * net / (1 + fraction * net) for mass, net in bets)

    if growth_slope(0) <= 0:
        return 0.0
    if all(net > -1 for _, net in bets) and growth_slope(1) >= 0:
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(_BISECTION_STEPS):
        mid = (low + high) / 2
        if mid in (low, high):
            break
        if growth_slope(mid) > 0:
            low = mid
        else:
            high = mid
    return low


def stake_fraction(
    probabilities: Sequence[float],
    schedule: PayoutSchedule,
    kelly_multiplier: float = KELLY_MULTIPLIER,
    max_fraction: float = MAX_STAKE_FRACTION,
) -> float:
    """Bankroll fraction to stake: fractional Kelly, capped."""
    return min(full_kelly(probabilities, schedule) * kelly_multiplier, max_fraction)
