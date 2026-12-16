from itertools import product
from math import log, prod

import pytest

from slip_scanner.pricing import (
    DevigMethod,
    PayoutSchedule,
    american_to_decimal,
    american_to_implied,
    break_even_probability,
    devig,
    expected_value,
    flex_break_even_probability,
    full_kelly,
    hit_distribution,
    stake_fraction,
)


@pytest.mark.parametrize(
    ("american", "decimal"), [(-110, 1.909091), (100, 2.0), (-100, 2.0), (150, 2.5), (-200, 1.5)]
)
def test_american_to_decimal(american, decimal):
    assert american_to_decimal(american) == pytest.approx(decimal, abs=1e-6)
    assert american_to_implied(american) == pytest.approx(1 / decimal, abs=1e-6)


@pytest.mark.parametrize("american", [0, 99, -99])
def test_invalid_american_odds(american):
    with pytest.raises(ValueError):
        american_to_decimal(american)


@pytest.mark.parametrize("method", list(DevigMethod))
def test_devig_even_market(method):
    assert devig(-110, -110, method) == pytest.approx((0.5, 0.5))


def test_devig_multiplicative_worked_example():
    over, under = devig(-130, 100, DevigMethod.MULTIPLICATIVE)
    assert over == pytest.approx(0.531, abs=5e-4)
    assert under == pytest.approx(0.469, abs=5e-4)


@pytest.mark.parametrize(("over", "under"), [(-130, 100), (-400, 300), (250, -320), (105, 105)])
def test_devig_power_satisfies_its_definition(over, under):
    fair_over, fair_under = devig(over, under, DevigMethod.POWER)
    assert fair_over + fair_under == pytest.approx(1)
    # One exponent must map both implied probabilities to their fair values.
    k_over = log(fair_over) / log(american_to_implied(over))
    k_under = log(fair_under) / log(american_to_implied(under))
    assert k_over == pytest.approx(k_under, rel=1e-9)


def test_power_takes_more_margin_from_the_longshot():
    _, multiplicative = devig(-400, 300, DevigMethod.MULTIPLICATIVE)
    _, power = devig(-400, 300, DevigMethod.POWER)
    assert power < multiplicative


def test_devig_rejects_unknown_method():
    with pytest.raises(ValueError):
        devig(-110, -110, "shin")


@pytest.mark.parametrize(
    ("legs", "multiplier", "expected"),
    [(3, 6, 0.550), (6, 10.64, 0.674), (7, 56.6, 0.562), (7, 23.48, 0.637)],
)
def test_break_even_worked_examples(legs, multiplier, expected):
    p = break_even_probability(multiplier, legs)
    assert p == pytest.approx(expected, abs=5e-4)
    assert expected_value([p] * legs, PayoutSchedule.all_or_nothing(legs, multiplier)) == pytest.approx(0)


def test_flex_break_even_exact_case():
    # With {3: 3x, 2: 1x}, EV = 3p^3 + 3p^2(1 - p) - 1 = 3p^2 - 1, so p = 1/sqrt(3).
    schedule = PayoutSchedule(legs=3, multipliers={3: 3, 2: 1})
    assert flex_break_even_probability(schedule) == pytest.approx(3**-0.5)


@pytest.mark.parametrize("multipliers", [{3: 0.5}, {2: 5, 3: 1}])
def test_flex_break_even_rejects_schedules_without_one(multipliers):
    with pytest.raises(ValueError):
        flex_break_even_probability(PayoutSchedule(legs=3, multipliers=multipliers))


def test_hit_distribution_matches_enumeration():
    probs = [0.52, 0.61, 0.55, 0.7, 0.48, 0.58]
    expected = [0.0] * (len(probs) + 1)
    for hits in product([0, 1], repeat=len(probs)):
        expected[sum(hits)] += prod(p if hit else 1 - p for p, hit in zip(probs, hits, strict=True))
    assert hit_distribution(probs) == pytest.approx(expected)
    assert sum(hit_distribution(probs)) == pytest.approx(1)


def test_hit_distribution_rejects_bad_probability():
    with pytest.raises(ValueError):
        hit_distribution([0.5, 1.2])


def test_expected_value_all_or_nothing():
    assert expected_value([0.6, 0.55, 0.58], PayoutSchedule.all_or_nothing(3, 6)) == pytest.approx(
        0.6 * 0.55 * 0.58 * 6 - 1
    )


def test_expected_value_flex():
    # Illustrative multipliers, not an app's payout table.
    schedule = PayoutSchedule(legs=3, multipliers={3: 3, 2: 1})
    # P(3) = 0.216, P(2) = 0.432
    assert expected_value([0.6] * 3, schedule) == pytest.approx(0.216 * 3 + 0.432 - 1)


def test_expected_value_rejects_leg_count_mismatch():
    with pytest.raises(ValueError):
        expected_value([0.6, 0.6], PayoutSchedule.all_or_nothing(3, 6))


@pytest.mark.parametrize("multipliers", [{4: 5.0}, {-1: 5.0}, {3: -1.0}])
def test_payout_schedule_validation(multipliers):
    with pytest.raises(ValueError):
        PayoutSchedule(legs=3, multipliers=multipliers)


def test_full_kelly_matches_closed_form():
    win = 0.6**3
    assert full_kelly([0.6] * 3, PayoutSchedule.all_or_nothing(3, 6)) == pytest.approx((win * 6 - 1) / 5)


def test_full_kelly_flex_maximises_log_growth():
    probs = [0.62, 0.6, 0.64]
    schedule = PayoutSchedule(legs=3, multipliers={3: 3, 2: 1})

    def growth(f):
        return sum(
            mass * log(1 + f * (schedule.multiplier(hits) - 1))
            for hits, mass in enumerate(hit_distribution(probs))
        )

    best = full_kelly(probs, schedule)
    assert 0 < best < 1
    assert growth(best) > growth(best - 0.001)
    assert growth(best) > growth(best + 0.001)


def test_no_stake_without_an_edge():
    assert stake_fraction([0.5] * 3, PayoutSchedule.all_or_nothing(3, 6)) == 0


def test_stake_is_quarter_kelly_below_the_cap():
    schedule = PayoutSchedule.all_or_nothing(3, 6)
    probs = [0.56] * 3
    assert stake_fraction(probs, schedule) == pytest.approx(full_kelly(probs, schedule) / 4)
    assert stake_fraction(probs, schedule) < 0.02


def test_stake_is_capped_at_two_percent():
    assert stake_fraction([0.7] * 3, PayoutSchedule.all_or_nothing(3, 6)) == 0.02
