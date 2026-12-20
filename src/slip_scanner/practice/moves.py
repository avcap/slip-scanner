"""Did the app move toward a flagged leg afterwards, and did the leg win?

A leg is flagged the first time a fair book, Pinnacle or FanDuel, rates it at the minimum value or more before
its game, whether or not a slip was placed. The app's own moves after that are the test of the flag: green
when the app moved toward the flagged side (its line moved that way, or that side's payout was cut or taken
down), red when it moved the other way, flat when it did not move before the game. Founder, 2026-12-19.
"""

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, text
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.db.models import LineFlag

MARKS = ("green", "red", "flat")
_EDGE = "LEAST(pp.fair_multiplicative, pp.fair_power) / pp.needs - 1"
_LEG = "bl.game_id = :game_id AND bl.player_alias_id = :player_alias_id AND bl.stat_alias_id = :stat_alias_id"

_FLAGS = text(f"""
    SELECT DISTINCT ON (bl.game_id, bl.player_alias_id, bl.stat_alias_id, pp.side)
           bl.game_id, bl.player_alias_id, bl.stat_alias_id, pp.side, bl.line,
           CASE WHEN pp.side = 'over' THEN bl.over_multiplier ELSE bl.under_multiplier END AS multiplier,
           pp.rated_at AS flagged_at, g.starts_at, g.away_team || ' at ' || g.home_team AS game,
           pa.raw_name AS player, sa.raw_name AS stat
      FROM practice_pick pp
      JOIN board_line bl ON bl.id = pp.board_line_id
      JOIN board_import bi ON bi.id = bl.board_import_id
      JOIN source s ON s.id = bi.source_id
      JOIN game g ON g.id = bl.game_id
      JOIN player_alias pa ON pa.id = bl.player_alias_id
      JOIN stat_alias sa ON sa.id = bl.stat_alias_id
      JOIN prop_snapshot ps ON ps.id = pp.fair_snapshot_id AND ps.captured_at = pp.fair_captured_at
      JOIN sportsbook sb ON sb.id = ps.sportsbook_id
     WHERE s.key = :app AND sb.key = ANY(:books) AND pp.needs IS NOT NULL AND pp.rated_at < g.starts_at
           AND {_EDGE} >= :minimum
     ORDER BY bl.game_id, bl.player_alias_id, bl.stat_alias_id, pp.side, pp.rated_at, pp.id
""")

# Each fair book's last rating of the flagged line and side, up to the moment of the flag.
_EDGES = text(f"""
    SELECT DISTINCT ON (sb.key) sb.key, {_EDGE} AS edge
      FROM practice_pick pp
      JOIN board_line bl ON bl.id = pp.board_line_id
      JOIN prop_snapshot ps ON ps.id = pp.fair_snapshot_id AND ps.captured_at = pp.fair_captured_at
      JOIN sportsbook sb ON sb.id = ps.sportsbook_id
     WHERE {_LEG} AND bl.line = :line AND pp.side = :side AND pp.needs IS NOT NULL
           AND pp.rated_at <= :flagged_at
     ORDER BY sb.key, pp.rated_at DESC, pp.id DESC
""")

# What the app did with the player's lines for that stat between the flag and the start of the game.
_CHANGES = text(f"""
    SELECT bl.line, bl.over_multiplier, bl.under_multiplier, bl.removed, bi.imported_at
      FROM board_line bl
      JOIN board_import bi ON bi.id = bl.board_import_id
     WHERE {_LEG} AND bi.imported_at > :flagged_at AND bi.imported_at < :starts_at
     ORDER BY bi.imported_at, bl.id
""")

_RESULT = text(f"""
    SELECT pp.result
      FROM practice_pick pp
      JOIN board_line bl ON bl.id = pp.board_line_id
     WHERE {_LEG} AND bl.line = :line AND pp.side = :side AND pp.result <> 'pending'
     ORDER BY pp.result IN ('won', 'lost', 'push') DESC, pp.graded_at
     LIMIT 1
""")


@dataclass(frozen=True)
class Change:
    """One saved change to an app line: a new line, new multipliers, or the line taken down."""

    line: Decimal
    over_multiplier: Decimal | None
    under_multiplier: Decimal | None
    removed: bool
    at: datetime


@dataclass(frozen=True)
class Move:
    mark: str
    at: datetime | None = None
    line: Decimal | None = None
    multiplier: Decimal | None = None


def judge(side: str, line: Decimal, multiplier: Decimal | None, changes: Sequence[Change]) -> Move:
    """Whether the app moved toward the flagged side, by where its line stood at the last change."""
    latest = {change.line: change for change in changes}
    if line not in latest:
        return Move("flat")
    now = latest[line]
    if now.removed:
        # The flagged line is gone. The newest line still up for the player and stat is where it moved to.
        up = [change for change in latest.values() if not change.removed]
        if not up:
            return Move("flat")
        moved = max(up, key=lambda change: change.at)
        toward = (moved.line > line) == (side == "over")
        return Move("green" if toward else "red", moved.at, moved.line, _side(moved, side))
    payout = _side(now, side)
    if multiplier is None or payout == multiplier:
        return Move("flat")
    if payout is None or payout < multiplier:
        return Move("green", now.at, line, payout)
    return Move("red", now.at, line, payout)


def _side(change: Change, side: str) -> Decimal | None:
    return change.over_multiplier if side == "over" else change.under_multiplier


def track(engine: Engine, *, minimum: float, books: Sequence[str], app: str = "underdog") -> int:
    """Save every flagged leg the log still holds, with its mark and result as they stand."""
    with engine.begin() as connection:
        flags = (
            connection.execute(_FLAGS, {"app": app, "minimum": minimum, "books": list(books)})
            .mappings()
            .all()
        )
        for flag in flags:
            leg = {name: flag[name] for name in ("game_id", "player_alias_id", "stat_alias_id", "side")}
            at_flag = {**leg, "line": flag["line"], "flagged_at": flag["flagged_at"]}
            edges = {key: float(edge) for key, edge in connection.execute(_EDGES, at_flag)}
            changes = [
                Change(*row)
                for row in connection.execute(_CHANGES, {**at_flag, "starts_at": flag["starts_at"]})
            ]
            move = judge(flag["side"], flag["line"], flag["multiplier"], changes)
            result = connection.execute(_RESULT, at_flag).scalar() or "pending"
            later = {
                "mark": move.mark,
                "moved_at": move.at,
                "moved_line": move.line,
                "moved_multiplier": move.multiplier,
                "result": result,
            }
            row = insert(LineFlag).values(
                app=app,
                **flag,
                pinnacle_edge=edges.get("pinnacle"),
                fanduel_edge=edges.get("fanduel"),
                **later,
            )
            connection.execute(
                row.on_conflict_do_update(
                    constraint="uq_line_flag_leg",
                    set_=later,
                    # Once the first ratings are in the archive, a later one looks like the first. The
                    # saved row is from the real first one, so it is left as it is.
                    where=LineFlag.flagged_at == row.excluded.flagged_at,
                )
            )
    return len(flags)


def load(connection: Connection) -> list[LineFlag]:
    rows = connection.execute(LineFlag.__table__.select().order_by(LineFlag.starts_at, LineFlag.flagged_at))
    return [LineFlag(**row._mapping) for row in rows]


def describe(flags: Sequence[LineFlag], timezone: ZoneInfo, *, newest: int = 20) -> Iterator[str]:
    if not flags:
        yield "No leg has been flagged yet."
        return
    marks = Counter(flag.mark for flag in flags)
    moved = marks["green"] + marks["red"]
    yield f"FLAGGED LEGS: {len(flags)}. Each was worth the minimum or more by a fair book before its game."
    yield (
        f"  The app moved toward the flag (green): {marks['green']}. Away from it (red): {marks['red']}. "
        f"No move (flat): {marks['flat']}."
    )
    if moved:
        green, red = marks["green"] / moved, marks["red"] / moved
        yield f"  Of the {moved} it moved on, {green:.0%} were green and {red:.0%} red."
    yield ""
    yield "HOW THEY CAME OUT"
    for name, group in (("All", flags), *((mark, [f for f in flags if f.mark == mark]) for mark in MARKS)):
        results = Counter(flag.result for flag in group)
        decided = results["won"] + results["lost"]
        rate = f"{results['won'] / decided:.0%} won" if decided else "none decided yet"
        yield (
            f"  {name.capitalize()}: {len(group)} flagged, {results['won']} won, {results['lost']} lost: "
            f"{rate}. "
            f"Not graded yet: {results['pending']}."
        )
    yield ""
    yield f"THE NEWEST {min(newest, len(flags))}"
    for flag in sorted(flags, key=lambda flag: flag.flagged_at, reverse=True)[:newest]:
        yield "  " + _text(flag, timezone)


def _text(flag: LineFlag, timezone: ZoneInfo) -> str:
    edges = [
        f"{book} {edge:+.1%}"
        for book, edge in (("Pinnacle", flag.pinnacle_edge), ("FanDuel", flag.fanduel_edge))
        if edge is not None
    ]
    teams = " at ".join(team.split()[-1] for team in flag.game.split(" at "))
    start = f"{flag.starts_at.astimezone(timezone):%a %-I:%M %p}"
    flagged = f"{flag.flagged_at.astimezone(timezone):%b %-d %-I:%M %p}"
    leg = f"{flag.player} {flag.side.upper()} {_number(flag.line)} {flag.stat.replace('_', ' ')}"
    moved, result = _moved(flag, timezone), flag.result.replace("_", " ")
    return (
        f"{flag.mark.upper()}: {leg} ({teams}, {start}). Flagged {flagged}: {'; '.join(edges)}. "
        f"{moved} Result: {result}."
    )


def _moved(flag: LineFlag, timezone: ZoneInfo) -> str:
    if flag.moved_at is None:
        return "The app did not move."
    when = f"{flag.moved_at.astimezone(timezone):%-I:%M %p}"
    if flag.moved_line != flag.line:
        return f"The app moved the line from {_number(flag.line)} to {_number(flag.moved_line)} at {when}."
    if flag.moved_multiplier is None:
        return f"The app took that side down at {when}."
    was, now = flag.multiplier, flag.moved_multiplier
    return f"The app changed that side's payout from {_number(was)}x to {_number(now)}x at {when}."


def _number(value: Decimal | None) -> str:
    return "none" if value is None else f"{float(value):g}"
