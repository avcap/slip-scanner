"""The better side of each app line, with its edge by the app's payouts. No I/O."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from slip_scanner.comparison.compare import AppChance, BetKey
from slip_scanner.payouts import Payouts


@dataclass(frozen=True)
class AppPick:
    item: AppChance
    side: str
    chance: float
    # What the app adds to this side's payout. None when the app never gives one.
    multiplier: Decimal | None
    # The chance at which the pick breaks even in the app's easiest entry. None without known payouts.
    needs: float | None

    @property
    def key(self) -> BetKey:
        return BetKey(self.item.key, self.item.line.source, self.item.line.line, self.side)

    @property
    def edge(self) -> float | None:
        return self.chance / self.needs - 1 if self.needs else None


def app_picks(chances: Iterable[AppChance], payouts: Payouts) -> list[AppPick]:
    """Best first."""
    picks = []
    for item in chances:
        line = item.line
        sides = [("over", item.over, line.over_multiplier), ("under", item.under, line.under_multiplier)]
        if line.over_multiplier is not None or line.under_multiplier is not None:
            sides = [side for side in sides if side[2] is not None]
        side, chance, multiplier = max(sides, key=lambda offer: _worth(*offer[1:]))
        app = payouts.get(line.source)
        # An entry's payout is multiplied by each of its picks' multipliers, so a higher one needs less.
        needs = app.easiest.needs / _worth(1, multiplier) if app else None
        picks.append(AppPick(item, side, chance, multiplier, needs))
    return sorted(picks, key=lambda pick: _worth(pick.chance, pick.multiplier), reverse=True)


def _worth(chance: float, multiplier: Decimal | None) -> float:
    return chance * float(1 if multiplier is None else multiplier)
