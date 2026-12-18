"""The payout file, against break-even chances worked out by hand."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from slip_scanner.payouts import AppPayouts, Entry, load_payouts

FILE = Path(__file__).parents[1] / "config" / "payouts.yaml"


def test_what_each_prizepicks_entry_needs():
    needs = {entry.name: entry.needs for entry in load_payouts(FILE)["prizepicks"].entries}
    # All correct: the nth root of 1 / payout.
    for picks, pays in {2: 3, 3: 6, 4: 10, 5: 20, 6: 37.5}.items():
        assert needs[f"{picks}-pick Power"] == pytest.approx((1 / pays) ** (1 / picks))
    # 2p^2 + 0.5 x 2p(1 - p) = 1 is p^2 + p = 1, and 3p^3 + 3p^2(1 - p) = 1 is 3p^2 = 1.
    assert needs["2-pick Flex"] == pytest.approx((5**0.5 - 1) / 2)
    assert needs["3-pick Flex"] == pytest.approx((1 / 3) ** 0.5)
    p, q = needs["6-pick Flex"], 1 - needs["6-pick Flex"]
    assert 25 * p**6 + 2 * 6 * p**5 * q + 0.4 * 15 * p**4 * q**2 == pytest.approx(1)


def test_the_easiest_entry_comes_first():
    payouts = load_payouts(FILE)["prizepicks"]
    assert payouts.easiest.name == "6-pick Flex"
    assert not payouts.verified


@pytest.mark.parametrize("pays", [{3: 6}, {2: 0.9}, {2: 3, 1: 4}])
def test_payouts_that_cannot_be_right_are_refused(pays):
    with pytest.raises(ValidationError):
        AppPayouts(verified=True, source="the app", entries=(Entry(name="2-pick", picks=2, pays=pays),))


def test_underdog_needs_what_its_own_line_data_says():
    """Its data values a normal pick at 1.87, so two or three of them fit the table."""
    needs = {entry.name: entry.needs for entry in load_payouts(FILE)["underdog"].entries}
    assert needs["2-pick Standard"] == pytest.approx(1 / 1.87, abs=0.001)
    assert needs["3-pick Standard"] == pytest.approx(1 / 1.87, abs=0.002)
    assert needs["6-pick Standard"] == pytest.approx((1 / 35) ** (1 / 6))


def test_sleeper_picks_need_only_their_own_payout():
    payouts = load_payouts(FILE)["sleeper"]
    assert (payouts.priced_per_pick, payouts.easiest.needs) == (True, 1)


def test_an_empty_file_has_no_payouts(tmp_path):
    (tmp_path / "payouts.yaml").write_text("# nothing yet")
    assert load_payouts(tmp_path / "payouts.yaml") == {}
