"""Which side of an app's line is the pick, and its edge."""

from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from slip_scanner.comparison.compare import AppPrice, BookPrice, Game, compare
from slip_scanner.comparison.picks import app_picks
from slip_scanner.payouts import AppPayouts, Entry

GAME = Game("Indiana Pacers", "Portland Trail Blazers", datetime(2026, 12, 18, tzinfo=UTC))
# Two picks at 4x need 50% each.
PAYOUTS = {
    "underdog": AppPayouts(
        verified=True, source="the app", entries=(Entry(name="2-pick", picks=2, pays={2: 4}),)
    )
}


def pick(over, under, *, payouts=PAYOUTS):
    """The pick on a line whose fair chances are 60% over and 40% under."""
    fair = BookPrice(
        1,
        GAME.starts_at,
        GAME.starts_at,
        GAME.starts_at,
        "pinnacle",
        "pinnacle",
        "Pinnacle",
        GAME,
        "Deni Avdija",
        "player_points",
        Decimal("26.5"),
        -150,
        150,
    )
    multipliers = (Decimal(side) if side else None for side in (over, under))
    line = AppPrice(1, "underdog", GAME, "Deni Avdija", "points", Decimal("26.5"), *multipliers)
    result = compare(
        [fair],
        [line],
        sport="basketball_nba",
        fair_book="pinnacle",
        timezone=ZoneInfo("America/New_York"),
    )
    [found] = app_picks(result.app_chances, payouts)
    return found


@pytest.mark.parametrize(
    ("over", "under", "side", "edge"),
    [
        (None, None, "over", 0.2),  # An app that never gives a multiplier.
        ("1", "1", "over", 0.2),
        ("0.8", "1.5", "under", 0.2),  # 40% x 1.5 beats 60% x 0.8.
        (None, "1", "under", -0.2),  # The over is not offered.
        ("0.7", None, "over", -0.16),
    ],
)
def test_the_side_that_is_worth_more(over, under, side, edge):
    found = pick(over, under)
    assert (found.side, found.edge) == (side, pytest.approx(edge))
    assert found.edge == pytest.approx(found.chance / found.needs - 1)


def test_no_edge_without_payouts():
    found = pick("1", "1", payouts={})
    assert (found.side, found.chance, found.edge) == ("over", pytest.approx(0.6), None)
