"""Slips placed by hand: saving them, settling them from the graded practice log, and their record."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, and_, func, select, update
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.comparison.compare import SIDES, plain
from slip_scanner.comparison.picks import AppPick
from slip_scanner.comparison.text import SELLERS, STAT_NAMES
from slip_scanner.db.models import (
    BoardLine,
    PlayerAlias,
    PracticePick,
    PropSnapshot,
    Slip,
    SlipLeg,
    SlipLegQuote,
    Source,
    Sportsbook,
    StatAlias,
)
from slip_scanner.slips import SlipCheck

DEVIG = "lower of multiplicative and power"
# A leg's result in the slip tables, by its app pick's result in the practice log.
LEG_RESULTS = {"won": "hit", "lost": "miss", "push": "push", "void": "void"}


@dataclass(frozen=True)
class LegRecord:
    text: str
    result: str
    actual: Decimal | None
    # The fair books that passed the leg when it was placed, by name. Empty when none did.
    passed_by: tuple[str, ...] = ()

    @property
    def passed_text(self) -> str:
        return f"passed by {' and '.join(self.passed_by)}" if self.passed_by else "no passing book saved"


@dataclass(frozen=True)
class SlipRecord:
    id: int
    placed_at: datetime
    app: str
    payout: float
    stake: Decimal
    funds: str | None
    rules_passed: bool | None
    rule_problems: str | None
    status: str
    returned: Decimal | None
    legs: tuple[LegRecord, ...]

    @property
    def profit(self) -> Decimal | None:
        return None if self.returned is None else self.returned - self.stake

    @property
    def needs_a_look(self) -> bool:
        """Open, with no leg pending or missed: a push or a void, which this does not settle."""
        return self.status == "open" and all(leg.result in ("hit", "push", "void") for leg in self.legs)


def save_slip(
    connection: Connection,
    check: SlipCheck,
    *,
    app: str,
    stake: Decimal,
    balance: Decimal,
    funds: str | None,
    placed_at: datetime,
) -> int:
    """Save a checked slip as placed, whether or not it passed, and return its id."""
    source_id = connection.execute(select(Source.id).where(Source.key == app)).scalar_one()
    slip_id = connection.execute(
        insert(Slip)
        .values(
            source_id=source_id,
            placed_at=placed_at,
            payout_type="all_or_nothing",
            payout_schedule={str(len(check.legs)): check.payout},
            stake=stake,
            bankroll=balance,
            expected_value=check.edge,
            funds=funds,
            rules_passed=check.passed,
            rule_problems="; ".join(check.problems) or None,
        )
        .returning(Slip.id)
    ).scalar_one()
    for number, leg in enumerate(check.legs, 1):
        # Every book's rating of the leg goes to the practice log, so each book is graded by itself.
        pick_ids = {view.book: _log_pick(connection, view.pick) for view in leg.views}
        pick, item = leg.pick, leg.pick.item
        game_id = connection.execute(
            select(BoardLine.game_id).where(BoardLine.id == item.line.row_id)
        ).scalar_one()
        leg_id = connection.execute(
            insert(SlipLeg)
            .values(
                slip_id=slip_id,
                leg_no=number,
                board_line_id=item.line.row_id,
                game_id=game_id,
                practice_pick_id=pick_ids[leg.view.book],
                side=pick.side,
                line=item.line.line,
                fair_probability=pick.chance,
                devig_method=DEVIG,
            )
            .returning(SlipLeg.id)
        ).scalar_one()
        # The prices of the books that passed the leg. Which books those were is read back from here.
        for view in leg.views:
            if view.passed:
                connection.execute(
                    insert(SlipLegQuote).values(
                        slip_leg_id=leg_id,
                        prop_snapshot_id=view.pick.item.fair.snapshot_id,
                        snapshot_captured_at=view.pick.item.fair.snapshot_at,
                        role="entry",
                    )
                )
    return slip_id


def _log_pick(connection: Connection, pick: AppPick) -> int:
    """This rating's row in the practice log, added if it is not there."""
    item = pick.item
    key = {
        "board_line_id": item.line.row_id,
        "fair_snapshot_id": item.fair.snapshot_id,
        "fair_captured_at": item.fair.snapshot_at,
        "side": pick.side,
        # A slip is checked from an ordinary read, never from one in sync with another book.
        "series": "normal",
    }
    index = SIDES.index(pick.side)
    connection.execute(
        insert(PracticePick)
        .values(
            **key,
            fair_priced_at=item.fair.priced_at,
            fair_multiplicative=item.multiplicative[index],
            fair_power=item.power[index],
            needs=pick.needs,
        )
        .on_conflict_do_nothing()
    )
    return connection.execute(
        select(PracticePick.id).where(*(getattr(PracticePick, name) == value for name, value in key.items()))
    ).scalar_one()


def settle(engine: Engine) -> int:
    """Copy graded app picks to the legs of open slips, and settle the slips that are decided.

    A missed leg loses the slip, and every leg hit wins it. A push or a void is left open for a look in the
    app: how the app pays then is not known here. Returns how many slips were settled. Safe to run again.
    """
    settled = 0
    with engine.begin() as connection:
        legs = connection.execute(
            select(SlipLeg.id, SlipLeg.slip_id, PracticePick.result, PracticePick.actual_value)
            .join(PracticePick, PracticePick.id == SlipLeg.practice_pick_id)
            .join(Slip, Slip.id == SlipLeg.slip_id)
            .where(Slip.status == "open")
        ).all()
        by_slip: dict[int, list[str]] = {}
        for leg in legs:
            result = LEG_RESULTS.get(leg.result, "pending")
            connection.execute(
                update(SlipLeg)
                .where(SlipLeg.id == leg.id)
                .values(result=result, actual_value=leg.actual_value)
            )
            by_slip.setdefault(leg.slip_id, []).append(result)
        for slip_id, results in by_slip.items():
            slip = connection.execute(
                select(Slip.stake, Slip.payout_schedule).where(Slip.id == slip_id)
            ).one()
            if len(results) != len(_legs(connection, slip_id)):
                continue
            if "miss" in results:
                returned = Decimal(0)
            elif all(result == "hit" for result in results):
                returned = (slip.stake * Decimal(str(slip.payout_schedule[str(len(results))]))).quantize(
                    Decimal("0.01")
                )
            else:
                continue
            connection.execute(
                update(Slip)
                .where(Slip.id == slip_id, Slip.status == "open")
                .values(status="settled", settled_at=func.clock_timestamp(), payout_amount=returned)
            )
            settled += 1
    return settled


def records(connection: Connection) -> list[SlipRecord]:
    """Every slip that points at the practice log, newest first."""
    rows = connection.execute(
        select(
            Slip.id,
            Slip.placed_at,
            Source.key.label("app"),
            Slip.payout_schedule,
            Slip.stake,
            Slip.funds,
            Slip.rules_passed,
            Slip.rule_problems,
            Slip.status,
            Slip.payout_amount,
            SlipLeg.id.label("leg_id"),
            SlipLeg.side,
            SlipLeg.line,
            SlipLeg.result,
            SlipLeg.actual_value,
            PlayerAlias.raw_name.label("player"),
            StatAlias.raw_name.label("stat"),
        )
        .join(Source, Source.id == Slip.source_id)
        .join(SlipLeg, SlipLeg.slip_id == Slip.id)
        .join(PracticePick, PracticePick.id == SlipLeg.practice_pick_id)
        .join(BoardLine, BoardLine.id == PracticePick.board_line_id)
        .join(PlayerAlias, PlayerAlias.id == BoardLine.player_alias_id)
        .join(
            PropSnapshot,
            and_(
                PropSnapshot.id == PracticePick.fair_snapshot_id,
                PropSnapshot.captured_at == PracticePick.fair_captured_at,
            ),
        )
        .join(StatAlias, StatAlias.id == PropSnapshot.stat_alias_id)
        .order_by(Slip.placed_at.desc(), Slip.id, SlipLeg.leg_no)
    ).all()
    passed_by: dict[int, list[str]] = {}
    for quote in connection.execute(
        select(SlipLegQuote.slip_leg_id, Sportsbook.key)
        .join(
            PropSnapshot,
            and_(
                PropSnapshot.id == SlipLegQuote.prop_snapshot_id,
                PropSnapshot.captured_at == SlipLegQuote.snapshot_captured_at,
            ),
        )
        .join(Sportsbook, Sportsbook.id == PropSnapshot.sportsbook_id)
        .where(SlipLegQuote.role == "entry")
        .order_by(Sportsbook.key.desc())
    ):
        passed_by.setdefault(quote.slip_leg_id, []).append(SELLERS.get(quote.key, quote.key))
    slips: dict[int, SlipRecord] = {}
    for row in rows:
        leg = LegRecord(
            f"{row.player} {row.side.upper()} {plain(row.line)} {STAT_NAMES.get(row.stat, row.stat)}",
            row.result,
            row.actual_value,
            tuple(passed_by.get(row.leg_id, ())),
        )
        if row.id in slips:
            slips[row.id] = replace(slips[row.id], legs=(*slips[row.id].legs, leg))
            continue
        slips[row.id] = SlipRecord(
            row.id,
            row.placed_at,
            row.app,
            float(next(iter(row.payout_schedule.values()))),
            row.stake,
            row.funds,
            row.rules_passed,
            row.rule_problems,
            row.status,
            row.payout_amount,
            (leg,),
        )
    return list(slips.values())


def describe(slips: list[SlipRecord], timezone: ZoneInfo) -> Iterator[str]:
    if not slips:
        yield "No placed slips saved yet. Save one with `slip-scanner slip ... --placed`."
        return
    settled = [slip for slip in slips if slip.status == "settled"]
    staked = sum((slip.stake for slip in settled), Decimal(0))
    profit = sum((slip.profit or Decimal(0) for slip in settled), Decimal(0))
    won = sum(slip.profit is not None and slip.profit > 0 for slip in settled)
    yield (
        f"PLACED SLIPS: {len(slips)}, {len(settled)} settled: {won} won, {len(settled) - won} lost, "
        f"${staked:.2f} staked, ${profit:+.2f}"
    )
    for passed, label in ((True, "passed the rules"), (False, "broke the rules")):
        group = [slip for slip in settled if slip.rules_passed is passed]
        if group:
            group_profit = sum((slip.profit or Decimal(0) for slip in group), Decimal(0))
            yield f"  {label}: {len(group)} settled, ${group_profit:+.2f}"
    # A leg both books passed counts for both.
    by_book: dict[str, list[str]] = {}
    for slip in slips:
        for leg in slip.legs:
            for book in leg.passed_by:
                by_book.setdefault(book, []).append(leg.result)
    for book, results in sorted(by_book.items(), reverse=True):
        hit, miss = results.count("hit"), results.count("miss")
        rate = f", {hit / (hit + miss):.0%} hit" if hit + miss else ""
        yield f"  legs {book} passed: {len(results)}, {hit} hit, {miss} missed{rate}"
    for slip in slips:
        when = slip.placed_at.astimezone(timezone)
        rules = {True: "passed the rules", False: "BROKE THE RULES", None: "not checked"}[slip.rules_passed]
        if slip.status == "settled":
            outcome = f"{'WON' if (slip.profit or 0) > 0 else 'LOST'} ${slip.profit:+.2f}"
        else:
            outcome = "CHECK THE APP: a push or void" if slip.needs_a_look else "open"
        funds = f", {slip.funds}" if slip.funds else ""
        yield (
            f"\n{when:%b %-d %-I:%M %p} {slip.app}: ${slip.stake:.2f}{funds} at {slip.payout:g}x, "
            f"{rules}. {outcome}"
        )
        for leg in slip.legs:
            actual = f" ({plain(leg.actual)})" if leg.actual is not None else ""
            yield f"  {leg.result.upper():>7}  {leg.text}{actual}, {leg.passed_text}"
        if slip.rule_problems:
            yield f"  Broke: {slip.rule_problems}"


def _legs(connection: Connection, slip_id: int) -> list[int]:
    return list(connection.execute(select(SlipLeg.id).where(SlipLeg.slip_id == slip_id)).scalars())
