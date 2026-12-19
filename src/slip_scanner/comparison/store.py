"""Writes the ratings and the app picks to the practice log."""

from collections.abc import Collection, Iterable

from sqlalchemy import Connection, bindparam, update
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.comparison.compare import SIDES, RatedBet
from slip_scanner.comparison.picks import AppPick
from slip_scanner.db.models import PracticeBet, PracticePick


def log_ratings(connection: Connection, bets: Iterable[RatedBet], *, minimum_value: float) -> int:
    """Add these ratings to the practice log, and return how many were new.

    A bet that was already rated at the same two prices is not added again.
    """
    rows = [
        {
            "price_snapshot_id": bet.price.snapshot_id,
            "price_captured_at": bet.price.snapshot_at,
            "fair_snapshot_id": bet.fair.snapshot_id,
            "fair_captured_at": bet.fair.snapshot_at,
            "side": bet.side,
            "fair_multiplicative": bet.fair_multiplicative,
            "fair_power": bet.fair_power,
            "value": bet.value,
            "flagged": False,
            "minimum_value": minimum_value,
        }
        for bet in bets
    ]
    if not rows:
        return 0
    added = connection.execute(insert(PracticeBet).on_conflict_do_nothing().returning(PracticeBet.id), rows)
    return len(added.all())


def log_picks(connection: Connection, picks: Iterable[AppPick], *, series: str = "normal") -> int:
    """Add these app picks to the practice log, and return how many were new.

    A pick whose line, multiplier and fair price are all the same as before in its series is not added again.
    """
    rows = [
        {
            "series": series,
            "board_line_id": pick.item.line.row_id,
            "fair_snapshot_id": pick.item.fair.snapshot_id,
            "fair_captured_at": pick.item.fair.snapshot_at,
            "fair_priced_at": pick.item.fair.priced_at,
            "side": pick.side,
            "fair_multiplicative": pick.item.multiplicative[SIDES.index(pick.side)],
            "fair_power": pick.item.power[SIDES.index(pick.side)],
            "needs": pick.needs,
        }
        for pick in picks
    ]
    if not rows:
        return 0
    added = connection.execute(insert(PracticePick).on_conflict_do_nothing().returning(PracticePick.id), rows)
    return len(added.all())


def mark_flagged(connection: Connection, bets: Collection[RatedBet], *, minimum_value: float) -> None:
    """Mark logged ratings that reached the cut-off on both looks."""
    if not bets:
        return
    connection.execute(
        update(PracticeBet.__table__)  # type: ignore[arg-type]
        .where(
            PracticeBet.price_snapshot_id == bindparam("price_id"),
            PracticeBet.price_captured_at == bindparam("price_at"),
            PracticeBet.fair_snapshot_id == bindparam("fair_id"),
            PracticeBet.fair_captured_at == bindparam("fair_at"),
            PracticeBet.side == bindparam("bet_side"),
        )
        .values(flagged=True, minimum_value=minimum_value),
        [
            {
                "price_id": bet.price.snapshot_id,
                "price_at": bet.price.snapshot_at,
                "fair_id": bet.fair.snapshot_id,
                "fair_at": bet.fair.snapshot_at,
                "bet_side": bet.side,
            }
            for bet in bets
        ],
    )
