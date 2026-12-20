"""When a book's number differs from the app's, is the book's the better guess?

A strategy of its own, kept apart from the ratings on the same number and from the flagged legs. The founder
trusts a sharp book's number over the app's: if Pinnacle has a prop at 8.5 and the app at 13.5, the under of
13.5. Each book is logged and graded by itself, to see whose number lands closest. Founder, 2026-12-19.

Nothing here passes a leg or prices one. A different number is not a price on the app's number.
"""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, RowMapping, text, update
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.collector.provider import ProviderError
from slip_scanner.comparison.compare import plain
from slip_scanner.comparison.text import STAT_NAMES, seller
from slip_scanner.db.models import LineGap, PracticePick
from slip_scanner.matching import SPORT_OF_MARKET, STATS, GameKey, game_key, player_key
from slip_scanner.practice.espn import GameState
from slip_scanner.practice.grade import Results, _Bet, _grade_game
from slip_scanner.pricing.devig import DevigMethod, devig

# The scan that is always kept: both numbers as they last stood before the game, whoever read them.
LAST = "last"

_GAMES = text("""
    SELECT g.id, g.home_team, g.away_team, g.starts_at FROM game g
""")

# When each game was last read with prices by each named pull of the collector, before it started.
_READS = text("""
    SELECT g.home_team, g.away_team, g.starts_at, cr.pull, max(gr.read_at) AS read_at
      FROM game_read gr
      JOIN collector_run cr ON cr.id = gr.collector_run_id
      JOIN game g ON g.id = gr.game_id
     WHERE cr.pull = ANY(:scans) AND gr.prices > 0 AND gr.read_at < g.starts_at
     GROUP BY g.home_team, g.away_team, g.starts_at, cr.pull
""")

_MOMENTS = "JOIN unnest(CAST(:games AS bigint[]), CAST(:moments AS timestamptz[])) AS at(game_id, moment)"

# The app's numbers that were up at each game's moment.
_APP_LINES = text(f"""
    SELECT * FROM (
        SELECT DISTINCT ON (bl.game_id, bl.player_alias_id, bl.stat_alias_id, bl.line)
               bl.game_id, bl.player_alias_id, bl.stat_alias_id, bl.line, bl.removed, bi.adapter,
               pa.raw_name AS player, sa.raw_name AS stat, g.home_team, g.away_team, g.starts_at
          FROM board_line bl
          JOIN board_import bi ON bi.id = bl.board_import_id
          JOIN source s ON s.id = bi.source_id
          JOIN game g ON g.id = bl.game_id
          JOIN player_alias pa ON pa.id = bl.player_alias_id
          JOIN stat_alias sa ON sa.id = bl.stat_alias_id
          {_MOMENTS} ON at.game_id = bl.game_id
         WHERE s.key = :app AND bi.imported_at <= at.moment
         ORDER BY bl.game_id, bl.player_alias_id, bl.stat_alias_id, bl.line, bi.imported_at DESC, bl.id DESC
    ) latest
     WHERE NOT removed
""")

# Every book's numbers that were up at each game's moment, with both sides priced.
_BOOK_LINES = text(f"""
    SELECT * FROM (
        SELECT DISTINCT ON (ps.sportsbook_id, ps.game_id, ps.player_alias_id, ps.stat_alias_id, ps.line)
               sb.key AS book, ps.line, ps.over_price, ps.under_price, ps.removed, ps.captured_at,
               pa.raw_name AS player, sa.raw_name AS stat, g.home_team, g.away_team, g.starts_at
          FROM prop_snapshot ps
          JOIN sportsbook sb ON sb.id = ps.sportsbook_id
          JOIN game g ON g.id = ps.game_id
          JOIN player_alias pa ON pa.id = ps.player_alias_id
          JOIN stat_alias sa ON sa.id = ps.stat_alias_id
          {_MOMENTS} ON at.game_id = ps.game_id
         WHERE ps.captured_at <= at.moment
         ORDER BY ps.sportsbook_id, ps.game_id, ps.player_alias_id, ps.stat_alias_id, ps.line,
                  ps.captured_at DESC
    ) latest
     WHERE NOT removed AND over_price IS NOT NULL AND under_price IS NOT NULL
""")

type _Prop = tuple[GameKey, str, str]


def track(
    engine: Engine,
    *,
    timezone: ZoneInfo,
    now: datetime,
    app: str = "underdog",
    scans: Sequence[str] = (),
) -> int:
    """Save each book's number beside the app's for every prop the log still holds. Returns how many.

    One row for each prop, book and scan. `scans` names the collector's pulls: each one's row holds the
    numbers as they stood when that pull last read the game. The `last` scan is always kept as well.
    """
    with engine.begin() as connection:
        rows = _gaps(connection, timezone, now, app, scans)
        for start in range(0, len(rows), 500):
            row = insert(LineGap).values(rows[start : start + 500])
            changing = (
                "app_line",
                "book_line",
                "difference",
                "over_price",
                "under_price",
                "book_seen_at",
                "side",
            )
            connection.execute(
                row.on_conflict_do_update(
                    constraint="uq_line_gap_prop_book_scan",
                    set_={name: row.excluded[name] for name in changing},
                    # A graded row is final: its numbers may be in the archive by now.
                    where=LineGap.result == "pending",
                )
            )
    return len(rows)


def _gaps(
    connection: Connection, timezone: ZoneInfo, now: datetime, app: str, scans: Sequence[str]
) -> list[dict[str, Any]]:
    games = connection.execute(_GAMES).mappings().all()
    # Every source's reads of one game count: the latest one is the scan's moment.
    reads: dict[tuple[GameKey, str], datetime] = {}
    for read in connection.execute(_READS, {"scans": list(scans)}).mappings():
        key = game_key(read["home_team"], read["away_team"], read["starts_at"], timezone), read["pull"]
        reads[key] = max(read["read_at"], reads.get(key, read["read_at"]))
    rows = []
    for scan in (LAST, *scans):
        moments = {}
        for game in games:
            if scan == LAST:
                # Before the game, and not later than now.
                moments[game["id"]] = min(game["starts_at"], now) - timedelta(microseconds=1)
                continue
            key = game_key(game["home_team"], game["away_team"], game["starts_at"], timezone), scan
            if key in reads:
                moments[game["id"]] = reads[key]
        if moments:
            rows += _gaps_at(connection, timezone, app, scan, moments)
    return rows


def _gaps_at(
    connection: Connection, timezone: ZoneInfo, app: str, scan: str, moments: Mapping[int, datetime]
) -> list[dict[str, Any]]:
    at = {"games": list(moments), "moments": list(moments.values())}
    app_lines: dict[_Prop, list[RowMapping]] = defaultdict(list)
    for line in connection.execute(_APP_LINES, {"app": app, **at}).mappings():
        market = STATS.get(line["adapter"].partition("/")[2], {}).get(line["stat"])
        if market:
            app_lines[_prop(line, market, timezone)].append(line)
    book_lines: dict[_Prop, dict[str, list[RowMapping]]] = defaultdict(lambda: defaultdict(list))
    for price in connection.execute(_BOOK_LINES, at).mappings():
        book_lines[_prop(price, price["stat"], timezone)][price["book"]].append(price)
    rows = []
    for prop, lines in app_lines.items():
        # With two numbers up for one prop, the app has no one number to compare.
        if len(lines) != 1:
            continue
        [line] = lines
        for book, prices in book_lines.get(prop, {}).items():
            main = min(prices, key=_from_even)
            side = (
                None if main["line"] == line["line"] else "under" if line["line"] > main["line"] else "over"
            )
            rows.append(
                {
                    "app": app,
                    "book": book,
                    "scan": scan,
                    **{name: line[name] for name in ("game_id", "player_alias_id", "stat_alias_id")},
                    **{name: line[name] for name in ("home_team", "away_team", "starts_at", "player")},
                    "stat": prop[2],
                    "app_line": line["line"],
                    "book_line": main["line"],
                    # In points: how far the book's number is above the app's. Below it when negative.
                    "difference": main["line"] - line["line"],
                    "over_price": main["over_price"],
                    "under_price": main["under_price"],
                    "book_seen_at": main["captured_at"],
                    "side": side,
                }
            )
    return rows


def _prop(row: RowMapping, market: str, timezone: ZoneInfo) -> _Prop:
    game = game_key(row["home_team"], row["away_team"], row["starts_at"], timezone)
    return game, player_key(row["player"]), market


def _from_even(price: RowMapping) -> tuple[float, Decimal]:
    """How far the price is from an even one. A book's main number is the one it prices closest to even."""
    over, _ = devig(price["over_price"], price["under_price"], DevigMethod.MULTIPLICATIVE)
    return abs(over - 0.5), price["line"]


def grade(engine: Engine, results: Mapping[str, Results], *, timezone: ZoneInfo, now: datetime) -> list[str]:
    """Fill in the final stat of every row whose game is over. Returns what could not be read."""
    with engine.connect() as connection:
        pending = connection.execute(
            LineGap.__table__.select().where(LineGap.result == "pending", LineGap.starts_at < now)
        ).all()
    games: dict[tuple[str, GameKey], list[Any]] = defaultdict(list)
    for row in pending:
        key = game_key(row.home_team, row.away_team, row.starts_at, timezone)
        games[SPORT_OF_MARKET[row.stat], key].append(row)
    errors, days = [], {}
    for (sport, key), rows in games.items():
        try:
            if (sport, key.day) not in days:
                days[sport, key.day] = {
                    game_key(game.home_team, game.away_team, game.starts_at, timezone): game
                    for game in results[sport].games(key.day)
                }
            game = days[sport, key.day].get(key)
            if game is None or game.state is GameState.UNFINISHED:
                continue
            # One look-up for each player and stat, by the practice log's own rules.
            asked = {
                (row.player, row.stat): _Bet(PracticePick, 0, "over", row.app_line, row.player, row.stat)
                for row in rows
            }
            grades = _grade_game(results[sport], game, asked.values())
        except ProviderError as error:
            errors.append(f"{rows[0].away_team} at {rows[0].home_team}: {error}")
            continue
        with engine.begin() as connection:
            for row in rows:
                found = grades[asked[row.player, row.stat]]
                result = (
                    found.result if found.actual is None else _result(row.side, row.app_line, found.actual)
                )
                connection.execute(
                    update(LineGap)
                    .where(LineGap.id == row.id)
                    .values(result=result, actual_value=found.actual)
                )
    return errors


def _result(side: str | None, line: Decimal, actual: int) -> str:
    if side is None:
        return "same"
    if actual == line:
        return "push"
    return "won" if (actual > line) == (side == "over") else "lost"


def load(connection: Connection) -> list[LineGap]:
    rows = connection.execute(LineGap.__table__.select().order_by(LineGap.starts_at, LineGap.id))
    return [LineGap(**row._mapping) for row in rows]


def describe(
    rows: Sequence[LineGap],
    *,
    first: Sequence[str],
    timezone: ZoneInfo,
    now: datetime,
    top: int = 15,
    looks: tuple[str, str] | None = None,
) -> Iterator[str]:
    """`first` names the books to show first. `looks` names the earlier and the later scan of the line lag."""
    if not rows:
        yield "No book's number has been compared with the app's yet."
        return
    by_scan: dict[str, dict[str, list[LineGap]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        by_scan[row.scan][row.book].append(row)
    seen = {row.book for row in rows}
    books = [*(book for book in first if book in seen), *sorted(seen - set(first))]
    scans = [*sorted(set(by_scan) - {LAST}), *([LAST] if LAST in by_scan else [])]
    yield "EACH BOOK'S NUMBER BESIDE THE APP'S, as they last stood before each game."
    yield "A test, kept apart from the legs that pass: a different number is not a price, and passes nothing."
    for scan in scans:
        if scans != [LAST]:
            yield ""
            title = "AS THEY LAST STOOD BEFORE EACH GAME" if scan == LAST else f"AT THE {scan.upper()} SCAN"
            yield f"=== {title} ==="
        for book in books:
            if book in by_scan[scan]:
                yield ""
                yield from _book(book, by_scan[scan][book])
    if looks:
        yield ""
        yield from _lag_text(lags(rows, *looks), books, timezone, now, looks)
    ahead: dict[tuple[int, int, int], list[LineGap]] = defaultdict(list)
    for row in rows:
        if row.starts_at > now and row.scan == LAST:
            ahead[row.game_id, row.player_alias_id, row.stat_alias_id].append(row)
    apart = [prop for prop in ahead.values() if any(row.side for row in prop)]
    yield ""
    if not apart:
        yield "No book has a different number from the app's for a game that is still to start."
        return
    listed = sorted(apart, key=lambda prop: (-max(_gap(row) for row in prop), prop[0].starts_at))[:top]
    yield f"DIFFERENT NUMBERS NOW, games still to start: {len(apart)} props. The furthest apart:"
    for prop in listed:
        yield "  " + _prop_text(prop, books, timezone)


@dataclass(frozen=True)
class Lag:
    """A line lag: the app's number stood still between two scans while a book's moved further from it."""

    # One row of the later scan for each book whose number differs from the app's. All on the same side.
    apart: tuple[LineGap, ...]
    # Of those books, the ones whose number moved further from the app's, with the number they moved from.
    moved: tuple[tuple[LineGap, Decimal], ...]

    @property
    def row(self) -> LineGap:
        return self.apart[0]


def lags(rows: Sequence[LineGap], early: str, late: str) -> list[Lag]:
    """The line lags between two scans, by the Lag Play method (lag_play/README.md).

    The app's number is the same at both scans. At the later one every book that differs from it is on the
    same side. Of those books at least one moved further to that side since the earlier scan, and none of
    them moved back.
    """
    props: dict[tuple[int, int, int], dict[str, dict[str, LineGap]]] = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        if row.scan in (early, late):
            props[row.game_id, row.player_alias_id, row.stat_alias_id][row.scan][row.book] = row
    found = []
    for prop in props.values():
        before, after = prop[early], prop[late]
        if not before or not after:
            continue
        if {row.app_line for row in (*before.values(), *after.values())} != {after[min(after)].app_line}:
            continue
        apart = [row for row in after.values() if row.side]
        if not apart or len({row.side for row in apart}) != 1:
            continue
        sign = 1 if apart[0].side == "over" else -1
        moves = [(row, before[row.book].book_line) for row in apart if row.book in before]
        if not moves or any(sign * (row.book_line - was) < 0 for row, was in moves):
            continue
        moved = tuple((row, was) for row, was in moves if row.book_line != was)
        if moved:
            found.append(Lag(tuple(apart), moved))
    return sorted(found, key=lambda lag: (lag.row.starts_at, lag.row.id))


def _lag_text(
    found: Sequence[Lag], books: Sequence[str], timezone: ZoneInfo, now: datetime, looks: tuple[str, str]
) -> Iterator[str]:
    early, late = looks
    yield f"=== LINE LAG: the app's number stood still from the {early} scan to the {late} scan, ==="
    yield "=== while a book's number moved further from it and none moved back ==="
    if not found:
        yield "None yet."
        return
    decided = [lag for lag in found if lag.row.result in ("won", "lost")]
    yield f"{len(found)} props. Taking the books' side: {_lag_record(decided)}."
    for book in books:
        mine = [lag for lag in decided if any(row.book == book for row, _ in lag.moved)]
        if mine:
            yield f"  Where {seller(book)}'s number moved: {_lag_record(mine)}."
    for count, label in ((1, "1 book"), (2, "2 books"), (3, "3 or more books")):
        group = [lag for lag in decided if min(len(lag.apart), 3) == count]
        if group:
            yield f"  {label} different from the app: {_lag_record(group)}."
    ahead = [lag for lag in found if lag.row.starts_at > now]
    if ahead:
        yield f"Games still to start: {len(ahead)}."
    for lag in ahead:
        row = lag.row
        teams = f"{row.away_team.split()[-1]} at {row.home_team.split()[-1]}"
        when = f"{row.starts_at.astimezone(timezone):%a %-I:%M %p}"
        moves = "; ".join(
            f"{seller(moved.book)} {plain(was)} to {plain(moved.book_line)}"
            for book in books
            for moved, was in lag.moved
            if moved.book == book
        )
        yield (
            f"  {row.player} {STAT_NAMES[row.stat]} ({teams}, {when}): the app stayed at "
            f"{plain(row.app_line)}. {moves}. So {str(row.side).upper()} {plain(row.app_line)}."
        )


def _lag_record(found: Sequence[Lag]) -> str:
    if not found:
        return "none graded yet"
    won = sum(1 for lag in found if lag.row.result == "won")
    return f"{len(found)} graded, {won} won, {len(found) - won} lost: {won / len(found):.0%} won"


def _book(book: str, rows: Sequence[LineGap]) -> Iterator[str]:
    name = seller(book)
    apart = [row for row in rows if row.side]
    same = len(rows) - len(apart)
    yield f"{name.upper()}: {len(rows)} props. Same number as the app: {same}. Different: {len(apart)}."
    decided = [row for row in apart if row.result in ("won", "lost")]
    if not decided:
        yield f"  Taking {name}'s side where the number differs: none graded yet."
        return
    yield f"  Taking {name}'s side where the number differs: {_record(decided)}."
    for label, low, high in (
        ("by 1 or less", 0, 1),
        ("by more than 1, up to 2", 1, 2),
        ("by more than 2", 2, None),
    ):
        group = [row for row in decided if _gap(row) > low and (high is None or _gap(row) <= high)]
        if group:
            yield f"    Different {label}: {_record(group)}."
    graded = [row for row in apart if row.actual_value is not None]
    closer = sum(1 for row in graded if _miss(row, row.book_line) < _miss(row, row.app_line))
    level = sum(1 for row in graded if _miss(row, row.book_line) == _miss(row, row.app_line))
    yield (
        f"  Whose number landed closer to the final stat, of those {len(graded)}: {name}'s {closer}, "
        f"the app's {len(graded) - closer - level}, level {level}."
    )


def _record(rows: Sequence[LineGap]) -> str:
    won = sum(1 for row in rows if row.result == "won")
    return f"{len(rows)} graded, {won} won, {len(rows) - won} lost: {won / len(rows):.0%} won"


def _gap(row: LineGap) -> Decimal:
    return abs(row.app_line - row.book_line)


def _miss(row: LineGap, line: Decimal) -> Decimal:
    assert row.actual_value is not None
    return abs(row.actual_value - line)


def _prop_text(prop: Sequence[LineGap], books: Sequence[str], timezone: ZoneInfo) -> str:
    row = prop[0]
    teams = f"{row.away_team.split()[-1]} at {row.home_team.split()[-1]}"
    when = f"{row.starts_at.astimezone(timezone):%a %-I:%M %p}"
    by_book = {row.book: row for row in prop}
    numbers = "; ".join(_number(by_book[book]) for book in books if book in by_book)
    return f"{row.player} {STAT_NAMES[row.stat]} ({teams}, {when}): the app {plain(row.app_line)}. {numbers}."


def _number(row: LineGap) -> str:
    if row.side is None:
        return f"{seller(row.book)} the same"
    return f"{seller(row.book)} {plain(row.book_line)}, so {row.side.upper()} {plain(row.app_line)}"
