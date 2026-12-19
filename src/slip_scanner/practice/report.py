"""How the practice log's ratings have held up."""

import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Sequence, Set
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, and_, select

from slip_scanner.comparison.text import SELLERS
from slip_scanner.db.models import (
    BoardLine,
    Game,
    PlayerAlias,
    PracticeBet,
    PracticePick,
    PropSnapshot,
    Source,
    Sportsbook,
    StatAlias,
)
from slip_scanner.matching import SPORT_OF_MARKET, GameKey, game_key, player_key
from slip_scanner.practice.grade import fair_price
from slip_scanner.pricing.odds import american_to_decimal

SPORT_NAMES = {"basketball_nba": "NBA", "americanfootball_nfl": "NFL"}
BAND_EDGES = (-0.05, 0.0, 0.01, 0.02, 0.03, 0.05)
# How long before the game a pick was rated, latest first: under this many minutes, and its name. 60 and 90
# are when to scan for a slip to place, for the NBA and the NFL.
TAKEN = ((60, "under 1 hour"), (90, "1 hour to 90 min"), (180, "1.5 to 3 hours"))
TAKEN_EARLIEST = "over 3 hours"


@dataclass(frozen=True)
class Rating:
    """One row of the practice log."""

    id: int
    # The same for every rating of one bet. A book can be read through two sources, which store their own
    # games and names, so this is worked out the way the comparison matches them, and not from ids.
    bet: tuple[object, ...]
    sport: str
    game: GameKey
    value: float
    odds: int
    flagged: bool
    result: str

    @property
    def profit(self) -> float:
        """Net return on a stake of 1."""
        if self.result == "push":
            return 0.0
        return american_to_decimal(self.odds) - 1 if self.result == "won" else -1.0


@dataclass(frozen=True)
class Pick:
    """One app pick of the practice log. An app pays per entry, so a pick has no profit of its own."""

    id: int
    # The same for every time the line was listed, whichever side was the better one.
    line: tuple[object, ...]
    sport: str
    app: str
    game: GameKey
    chance: float
    needs: float | None
    result: str
    # The book whose fair price rated it.
    book: str = "pinnacle"
    # How long before the game started it was rated. None when that is not known.
    minutes_before: float | None = None
    # "synced" when the book was read the moment another book put out a new price.
    series: str = "normal"

    @property
    def group(self) -> str:
        """What its results are counted under: the book, with its in-sync reads kept apart."""
        return self.book if self.series == "normal" else f"{self.book} {self.series}"

    @property
    def taken(self) -> str | None:
        """The name of the stretch before the game it was rated in."""
        if self.minutes_before is None:
            return None
        return next((name for limit, name in TAKEN if self.minutes_before < limit), TAKEN_EARLIEST)

    @property
    def edge(self) -> float | None:
        return self.chance / self.needs - 1 if self.needs else None


@dataclass(frozen=True)
class Summary:
    bets: int
    games: int
    promised: float
    actual: float
    # 95% range of luck, either way. Bets on one game move together, so this counts games, not bets.
    luck: float


def load(connections: Sequence[Connection], timezone: ZoneInfo) -> list[Rating]:
    """The whole practice log, oldest first, from the archive and the live database."""
    ratings: dict[int, Rating] = {}
    for connection in connections:
        # A row can be in both for a while. It has the same id in each.
        ratings |= {rating.id: rating for rating in _read(connection, timezone)}
    return sorted(ratings.values(), key=lambda rating: rating.id)


def _read(connection: Connection, timezone: ZoneInfo) -> Iterator[Rating]:
    query = (
        select(
            PracticeBet.id,
            PracticeBet.value,
            PracticeBet.side,
            PracticeBet.flagged,
            PracticeBet.result,
            PropSnapshot.sportsbook_id,
            PropSnapshot.line,
            PropSnapshot.over_price,
            PropSnapshot.under_price,
            Game.home_team,
            Game.away_team,
            Game.starts_at,
            PlayerAlias.raw_name.label("player"),
            StatAlias.raw_name.label("stat"),
        )
        .join(
            PropSnapshot,
            and_(
                PropSnapshot.id == PracticeBet.price_snapshot_id,
                PropSnapshot.captured_at == PracticeBet.price_captured_at,
            ),
        )
        .join(Game, Game.id == PropSnapshot.game_id)
        .join(PlayerAlias, PlayerAlias.id == PropSnapshot.player_alias_id)
        .join(StatAlias, StatAlias.id == PropSnapshot.stat_alias_id)
    )
    for row in connection.execute(query):
        game = game_key(row.home_team, row.away_team, row.starts_at, timezone)
        yield Rating(
            id=row.id,
            bet=(row.sportsbook_id, game, player_key(row.player), row.stat, row.line, row.side),
            sport=SPORT_OF_MARKET[row.stat],
            game=game,
            value=row.value,
            odds=row.over_price if row.side == "over" else row.under_price,
            flagged=row.flagged,
            result=row.result,
        )


def load_picks(connections: Sequence[Connection], timezone: ZoneInfo) -> list[Pick]:
    """Every app pick, oldest first, from the archive and the live database."""
    query = (
        select(
            PracticePick.id,
            PracticePick.fair_multiplicative,
            PracticePick.fair_power,
            PracticePick.needs,
            PracticePick.result,
            PracticePick.rated_at,
            PracticePick.series,
            BoardLine.line,
            Source.key.label("app"),
            Sportsbook.key.label("book"),
            Game.home_team,
            Game.away_team,
            Game.starts_at,
            PlayerAlias.raw_name.label("player"),
            StatAlias.raw_name.label("stat"),
        )
        .join(BoardLine, BoardLine.id == PracticePick.board_line_id)
        .join(PropSnapshot, fair_price())
        .join(Sportsbook, Sportsbook.id == PropSnapshot.sportsbook_id)
        .join(Game, Game.id == BoardLine.game_id)
        .join(Source, Source.id == Game.source_id)
        .join(PlayerAlias, PlayerAlias.id == BoardLine.player_alias_id)
        .join(StatAlias, StatAlias.id == PropSnapshot.stat_alias_id)
    )
    picks: dict[int, Pick] = {}
    for connection in connections:
        for row in connection.execute(query):
            game = game_key(row.home_team, row.away_team, row.starts_at, timezone)
            picks[row.id] = Pick(
                id=row.id,
                line=(row.app, game, player_key(row.player), row.stat, row.line),
                sport=SPORT_OF_MARKET[row.stat],
                app=row.app,
                game=game,
                chance=min(row.fair_multiplicative, row.fair_power),
                needs=row.needs,
                result=row.result,
                book=row.book,
                minutes_before=(row.starts_at - row.rated_at).total_seconds() / 60,
                series=row.series,
            )
    return sorted(picks.values(), key=lambda pick: pick.id)


def graded_bets(ratings: Collection[Rating], *, flagged: bool) -> list[Rating]:
    """Each graded bet once: when it was first flagged, or else as it was last rated before the game."""
    graded = [rating for rating in ratings if rating.result in ("won", "lost", "push")]
    if flagged:
        graded = [rating for rating in reversed(graded) if rating.flagged]
    return list({rating.bet: rating for rating in graded}.values())


def summarize(bets: Sequence[Rating]) -> Summary:
    by_game: dict[GameKey, list[Rating]] = defaultdict(list)
    for bet in bets:
        by_game[bet.game].append(bet)
    actual = sum(bet.profit for bet in bets) / len(bets)
    return Summary(
        bets=len(bets),
        games=len(by_game),
        promised=sum(bet.value for bet in bets) / len(bets),
        actual=actual,
        luck=_luck([[bet.profit - actual for bet in game] for game in by_game.values()]),
    )


def _luck(games: Iterable[Sequence[float]]) -> float:
    """The 95% range of an average, from how far each bet of each game was from it."""
    games = list(games)
    return 1.96 * math.sqrt(sum(sum(game) ** 2 for game in games)) / sum(map(len, games))


def describe(
    ratings: Collection[Rating],
    picks: Collection[Pick] = (),
    *,
    minimum: float = 0.03,
    unchecked: Set[str] = frozenset(),
) -> Iterator[str]:
    """Each sport by itself, because the 3% rule may hold in one and not in the other."""
    sports = sorted({rating.sport for rating in ratings} | {pick.sport for pick in picks})
    for number, sport in enumerate(sports):
        if len(sports) > 1:
            yield f"{'\n' if number else ''}{SPORT_NAMES[sport]}"
        yield from _describe([rating for rating in ratings if rating.sport == sport])
        yield from _describe_picks([pick for pick in picks if pick.sport == sport], minimum, unchecked)
    if not sports:
        yield from _describe(())


def _describe_picks(picks: Collection[Pick], minimum: float, unchecked: Set[str]) -> Iterator[str]:
    if not picks:
        return
    counts = Counter(pick.result for pick in picks)
    yield "\nApp picks: " + ", ".join(f"{count} {result}" for result, count in sorted(counts.items()))
    # The side can change while a line is up, so the last one each book rated is the pick.
    last = {(pick.group, pick.line): pick for pick in picks if pick.result in ("won", "lost")}
    by_book: dict[str, dict[str, list[Pick]]] = defaultdict(lambda: defaultdict(list))
    for pick in last.values():
        by_book[pick.group][pick.app].append(pick)
    if not by_book:
        return
    yield "\nEvery app pick once, as it was last listed. How often they should win, did win, and have to win:"
    yield f"  {'app':>16} {'picks':>6} {'games':>6} {'expected':>9} {'won':>8} {'needed':>7}  could be luck"
    # Each fair book by itself, to show which one's chances come true.
    for book, by_app in sorted(by_book.items(), reverse=True):
        yield f"  {_group_name(book)}:"
        for app, chosen in sorted(by_app.items()):
            yield _pick_row(app, chosen)
            if good := [pick for pick in chosen if pick.edge is not None and pick.edge >= minimum]:
                yield _pick_row(f"{minimum:+.0%} or more", good)
    yield "\nEarly against late: the picks by how long before the game they were rated, all apps together."
    yield "A line counts once in each stretch it was rated in, at its last side there."
    for book in sorted(by_book, reverse=True):
        yield f"  {_group_name(book)}:"
        graded = [pick for pick in picks if pick.group == book and pick.result in ("won", "lost")]
        for name in (*(name for _, name in TAKEN), TAKEN_EARLIEST):
            if chosen := list({pick.line: pick for pick in graded if pick.taken == name}.values()):
                yield _pick_row(name, chosen)
                if good := [pick for pick in chosen if pick.edge is not None and pick.edge >= minimum]:
                    yield _pick_row(f"{minimum:+.0%} or more", good)
    if unsure := sorted(unchecked & {app for by_app in by_book.values() for app in by_app}):
        yield f'  Payouts not checked by you, so "needed" may be wrong: {", ".join(unsure)}'


def _group_name(group: str) -> str:
    book, _, series = group.partition(" ")
    name = f"By {SELLERS.get(book, book)}'s fair price"
    return f"{name}, read the moment another book put out a new price" if series else name


def _pick_row(name: str, picks: Sequence[Pick]) -> str:
    by_game: dict[GameKey, list[Pick]] = defaultdict(list)
    for pick in picks:
        by_game[pick.game].append(pick)
    won = sum(pick.result == "won" for pick in picks) / len(picks)
    expected = sum(pick.chance for pick in picks) / len(picks)
    needs = [pick.needs for pick in picks if pick.needs is not None]
    needed = f"{sum(needs) / len(needs):.1%}" if needs else "-"
    luck = _luck([[(pick.result == "won") - won for pick in game] for game in by_game.values()])
    could_be = f"+/-{luck:.1%}" if len(by_game) > 1 else "only one game"
    return (
        f"  {name:>16} {len(picks):>6} {len(by_game):>6} {expected:>9.1%} {won:>8.1%} {needed:>7}  {could_be}"
    )


def _describe(ratings: Collection[Rating]) -> Iterator[str]:
    counts = Counter(rating.result for rating in ratings)
    yield "Ratings: " + (", ".join(f"{count} {result}" for result, count in sorted(counts.items())) or "none")
    bets = graded_bets(ratings, flagged=False)
    if not bets:
        return
    yield "\nEvery bet once, at its last rating. A stake of 1 on each:"
    yield f"  {'rated worth':>16} {'bets':>6} {'games':>6} {'promised':>9} {'actual':>8}  could be luck"
    edges = (-math.inf, *BAND_EDGES, math.inf)
    for low, high in zip(edges, edges[1:], strict=False):
        if band := [bet for bet in bets if low <= bet.value < high]:
            yield _row(_band_name(low, high), summarize(band))
    yield _row("all", summarize(bets))
    if first := graded_bets(ratings, flagged=True):
        yield _row("flagged", summarize(first))


def _band_name(low: float, high: float) -> str:
    if low == -math.inf:
        return f"under {high:+.0%}"
    if high == math.inf:
        return f"{low:+.0%} or more"
    return f"{_percent(low)} to {_percent(high)}"


def _percent(value: float) -> str:
    return f"{value:+.0%}" if value else "0%"


def _row(name: str, item: Summary) -> str:
    luck = f"+/-{item.luck:.1%}" if item.games > 1 else "only one game"
    return f"  {name:>16} {item.bets:>6} {item.games:>6} {item.promised:>+9.1%} {item.actual:>+8.1%}  {luck}"
