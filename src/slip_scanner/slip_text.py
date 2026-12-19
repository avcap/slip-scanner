"""The slip checker's output as plain text."""

from collections.abc import Iterator, Sequence
from decimal import Decimal
from zoneinfo import ZoneInfo

from slip_scanner.comparison.text import seller
from slip_scanner.slips import Leg, Rules, SlipCheck, Suggestion


def leg_list(
    legs: Sequence[Leg],
    suggestions: Sequence[Suggestion],
    *,
    app: str,
    rules: Rules,
    balance: Decimal | None,
    timezone: ZoneInfo,
) -> Iterator[str]:
    """The legs worth it, numbered, then the best slips of them."""
    limit = round(rules.max_price_age.total_seconds() / 60)
    yield (
        f"LEGS THAT PASS THE RULES on {seller(app)}: {len(legs)}. Each has {rules.fair_names}'s price on the "
        f"same line and is worth {rules.minimum_edge:.0%} or more by one of them. A price over {limit} min "
        "old does not count."
    )
    for number, leg in enumerate(legs, 1):
        yield f"  {number}. {_leg(leg, timezone)}"
    if len(legs) < 2:
        yield "\nNO BET: fewer than 2 legs pass. Do not fill a slip with legs that don't."
        return
    yield "\nBEST SLIPS OF THEM, by the app's multipliers. The app can show less; check the payout it shows:"
    for suggestion in suggestions:
        numbers = " + ".join(str(legs.index(leg) + 1) for leg in suggestion.legs)
        same = " Same game: the chance assumes the legs are independent." if suggestion.same_game else ""
        yield (
            f"  {suggestion.entry}: legs {numbers}, about {suggestion.payout:.2f}x, "
            f"chance {suggestion.chance:.1%}, worth {suggestion.edge:+.1%}.{same}"
        )
    best = suggestions[0] if suggestions else None
    if best:
        numbers = ",".join(str(legs.index(leg) + 1) for leg in best.legs)
        balance_text = f"{balance:g}" if balance is not None else "<app balance>"
        yield (
            f"\nBefore placing, check it with the payout the app shows:\n"
            f"  slip-scanner slip --legs {numbers} --payout <payout shown> --balance {balance_text} "
            "--stake <stake>"
        )


def synced_legs(legs: Sequence[Leg], timezone: ZoneInfo) -> Iterator[str]:
    """The legs of one in-sync read that pass. Not numbered: a slip is checked from the ordinary list."""
    passing = [leg for leg in legs if leg.passed]
    yield f"  Legs that pass now: {len(passing)}"
    for leg in passing:
        yield f"    {_leg(leg, timezone)}"


def verdict(check: SlipCheck, *, rules: Rules, timezone: ZoneInfo) -> Iterator[str]:
    if check.passed:
        yield f"OK TO PLACE: worth {check.edge:+.1%} at {check.payout:g}x, chance {check.chance:.1%}."
    else:
        yield "REFUSED. Do not place this slip:"
        yield from (f"  - {problem}" for problem in check.problems)
    for number, leg in enumerate(check.legs, 1):
        yield f"  Leg {number}: {_leg(leg, timezone)}"
    if check.legs:
        yield (
            f"  Slip: chance {check.chance:.1%}, worth {check.edge:+.1%} "
            f"at the {check.payout:g}x the app shows."
        )
    if check.same_game:
        yield "  Same game: the chance assumes the legs are independent."
    if check.stake_limit > 0:
        share = f"{rules.max_stake_share:.0%}"
        yield (
            f"  Most to stake: ${check.stake_limit:.2f} "
            f"(quarter Kelly, at most {share} of the balance and ${rules.max_stake:g})."
        )
    elif check.legs:
        yield "  Most to stake: nothing, this slip has no edge."


def _leg(leg: Leg, timezone: ZoneInfo) -> str:
    """Says which books passed the leg, then each book's own number and how old its price is."""
    pick = leg.pick
    game = pick.item.line.game
    assert game is not None  # Lines without a game are not compared.
    teams = f"{game.away_team.split()[-1]} at {game.home_team.split()[-1]}"
    when = f"{game.starts_at.astimezone(timezone):%a %-I:%M %p}"
    multiplier = "" if pick.multiplier in (None, 1) else f", pays {pick.multiplier:g}x"
    needs = f"; needs {pick.needs:.1%}" if pick.needs else ""
    status = leg.passed_text
    if leg.stale:
        status = "NOT PASSED NOW, every price that likes it is too old: check again before placing"
    books = "; ".join(view.text for view in leg.views)
    return f"{leg.text}{multiplier}: {status}. {books}{needs} ({teams}, {when})"
