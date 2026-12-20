"""The comparison as plain text."""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from slip_scanner.collector.config import CollectorConfig
from slip_scanner.comparison.compare import (
    AppPrice,
    BookPrice,
    DifferentLine,
    Game,
    PropKey,
    RatedBet,
    plain,
)
from slip_scanner.comparison.picks import AppPick, app_picks
from slip_scanner.comparison.run import ComparisonReport
from slip_scanner.matching import GameKey
from slip_scanner.payouts import AppPayouts, Payouts
from slip_scanner.pricing.odds import american_to_implied

SELLERS = {
    "ballybet": "Bally Bet",
    "betmgm": "BetMGM",
    "betonlineag": "BetOnline",
    "betrivers": "BetRivers",
    "bovada": "Bovada",
    "draftkings": "DraftKings",
    "espnbet": "ESPN Bet",
    "fanduel": "FanDuel",
    "hardrockbet": "Hard Rock",
    "pinnacle": "Pinnacle",
    "prizepicks": "PrizePicks",
    "sleeper": "Sleeper",
    "underdog": "Underdog",
}
STAT_NAMES = {
    "player_points": "points",
    "player_rebounds": "rebounds",
    "player_assists": "assists",
    "player_points_rebounds_assists": "points + rebounds + assists",
    "player_threes": "threes made",
    "player_steals": "steals",
    "player_blocks": "blocks",
    "player_points_rebounds": "points + rebounds",
    "player_points_assists": "points + assists",
    "player_rebounds_assists": "rebounds + assists",
    "player_pass_yds": "passing yards",
    "player_pass_completions": "completions",
    "player_pass_attempts": "pass attempts",
    "player_pass_tds": "passing touchdowns",
    "player_pass_interceptions": "interceptions thrown",
    "player_rush_yds": "rushing yards",
    "player_rush_attempts": "rush attempts",
    "player_receptions": "receptions",
    "player_reception_yds": "receiving yards",
    "player_field_goals": "field goals made",
}
SHORT_LIST = 10
HEADER = "    Edge  Chance   Needs  Pick"


def describe(
    report: ComparisonReport, config: CollectorConfig, payouts: Payouts, *, show_all: bool = False
) -> Iterator[str]:
    result, timezone = report.comparison, config.timezone
    fair_book = seller(config.comparison.fair_book)
    limit = None if show_all else SHORT_LIST

    minimum = config.comparison.minimum_value
    yield f"WORTH {minimum:.1%} OR MORE, CHECKED TWICE: {len(report.flagged)}"
    yield from (f"  {book_bet(bet, timezone)}" for bet in report.flagged)
    if not report.flagged:
        yield "  None right now."
    picks = app_picks(result.app_chances, payouts)
    worth = [pick for pick in picks if pick.edge is not None and pick.edge >= minimum]
    yield f"\nAPP PICKS WITH AN EDGE OF {minimum:.1%} OR MORE, ONE LOOK: {len(worth)}"
    for pick in worth:
        app = pick.item.line.source
        unchecked = "" if payouts[app].verified else " [payouts not checked by you]"
        yield f"  {seller(app)}: {app_pick(pick, payouts[app], timezone).strip()}{unchecked}"
    if not worth:
        yield "  None right now."
    if report.dropped:
        yield f"\nDROPPED ON THE SECOND LOOK: {len(report.dropped)}"
        yield from (f"  {book_bet(item.bet, timezone)}: {item.reason}" for item in report.dropped)

    best_bets = _best_bets(report.current)
    if len(games := _best_by_game(best_bets, picks, payouts, timezone)) > 1:
        yield f"\nBEST PICK IN EACH GAME, WORTH IT OR NOT: {len(games)} games"
        yield from games
    for book, bets in best_bets.items():
        yield f"\n{seller(book).upper()}, BEST FIRST: {len(bets)} picks"
        yield f"  Edge: average profit per $1 if {fair_book}'s fair chance is right."
        yield HEADER
        yield from _short([f"  {_book_row(bet, timezone)}" for bet in bets], limit)
    for app in config.apps:
        if on_app := [pick for pick in picks if pick.item.line.source == app]:
            yield f"\n{seller(app).upper()}, BEST FIRST: {len(on_app)} picks"
            yield from _app_section(app, on_app, payouts.get(app), timezone, limit)

    if result.different_lines:
        yield f"\nLINE DIFFERENT FROM {fair_book.upper()}'S, SO NO EDGE: {len(result.different_lines)}"
        widest = sorted(result.different_lines, key=_gap, reverse=True)
        yield from _short([_different(item) for item in widest], limit)
    for twice in result.ambiguous:
        yield f"\nSAME NAME TWICE at {seller(twice.source)}, left out: {', '.join(twice.players)}"
    if similar := [name for name in result.unmatched if name.similar]:
        yield f"\nCOULD BE THE SAME PLAYER, left out: {len(similar)}"
        for name in similar:
            yield f"  {seller(name.seller)} has {name.player}; {fair_book} has {', '.join(name.similar)}"
    if others := sorted({name.player for name in result.unmatched if not name.similar}):
        yield f"\nPLAYERS {fair_book.upper()} DOES NOT HAVE: {len(others)}"
        yield from _short([f"  {name}" for name in others], limit)
    if without := sorted(result.games_without_fair_price, key=lambda game: game.starts_at):
        yield f"\nNO {fair_book.upper()} PRICES IN THIS READ: {len(without)} games"
        yield from (f"  {_game(game, timezone)}" for game in without)

    yield f"\nPractice log: {report.logged} ratings and {report.logged_picks} app picks added."
    if ages := [minutes_old(bet.price.read_at, bet.fair) for bet in report.current]:
        yield f"{fair_book}'s prices were {min(ages)} to {max(ages)} minutes old."


def seller(key: str) -> str:
    return SELLERS.get(key, key)


def _short(lines: Sequence[str], limit: int | None) -> Iterator[str]:
    yield from lines[:limit]
    if limit is not None and len(lines) > limit:
        yield f"  ... and {len(lines) - limit} more"


def _best_bets(rated: Iterable[RatedBet]) -> dict[str, list[RatedBet]]:
    """Each book's bets, best first, with only the better side of each line."""
    best: dict[str, dict[tuple[PropKey, Decimal], RatedBet]] = defaultdict(dict)
    for bet in sorted(rated, key=lambda bet: bet.value, reverse=True):
        best[bet.key.seller].setdefault((bet.key.prop, bet.key.line), bet)
    return {book: list(bets.values()) for book, bets in best.items()}


def _best_by_game(
    bets: dict[str, list[RatedBet]], picks: Iterable[AppPick], payouts: Payouts, timezone: ZoneInfo
) -> list[str]:
    """The pick with the highest edge in each game, at any book or app, by start."""
    best: dict[GameKey, tuple[float, datetime, str]] = {}

    def offer(prop: PropKey, edge: float, game: Game, text: str) -> None:
        if prop.game not in best or edge > best[prop.game][0]:
            best[prop.game] = (edge, game.starts_at, text)

    for book, offered in bets.items():
        for bet in offered:
            row = _book_row(bet, timezone).strip()
            offer(bet.key.prop, bet.value, bet.price.game, f"  {seller(book)}: {row}")
    for pick in picks:
        app, game = pick.item.line.source, pick.item.line.game
        if pick.edge is not None and game is not None:
            unchecked = "" if payouts[app].verified else " [payouts not checked by you]"
            row = app_pick(pick, payouts[app], timezone).strip()
            offer(pick.item.key, pick.edge, game, f"  {seller(app)}: {row}{unchecked}")
    return [text for _, _, text in sorted(best.values(), key=lambda item: item[1])]


def _book_row(bet: RatedBet, timezone: ZoneInfo) -> str:
    pick = f"{_pick(bet.price, bet.side, bet.key.prop.stat)} at {bet.odds:+d}"
    needs = american_to_implied(bet.odds)
    return _row(bet.value, bet.probability, needs, pick, bet.price.game, timezone)


def _app_section(
    app: str, picks: Sequence[AppPick], payouts: AppPayouts | None, timezone: ZoneInfo, limit: int | None
) -> Iterator[str]:
    if payouts is None:
        yield "  No edge: its payouts are not in config/payouts.yaml."
    elif payouts.priced_per_pick:
        yield "  Edge: every pick shows its own payout, and an entry pays them multiplied together."
    else:
        yield f"  Edge: for a {payouts.easiest.name} entry, the easiest one. Each pick needs:"
        yield "  " + ", ".join(f"{entry.name} {entry.needs:.1%}" for entry in payouts.entries)
    if payouts and not payouts.verified:
        yield f"  NOT CHECKED BY YOU: these payouts are from {payouts.source}"
    if payouts and payouts.note:
        yield f"  {payouts.note}"
    yield HEADER
    yield from _short([f"  {app_pick(pick, payouts, timezone)}" for pick in picks], limit)


def app_pick(pick: AppPick, payouts: AppPayouts | None, timezone: ZoneInfo) -> str:
    text = _pick(pick.item.line, pick.side, pick.item.key.stat)
    if pick.multiplier is not None and payouts and payouts.priced_per_pick:
        text += f", pays {pick.multiplier:g}x"
    elif pick.multiplier not in (None, 1):
        text += f", pays {pick.multiplier:g} times the normal amount"
    assert pick.item.line.game is not None  # Lines without a game are not compared.
    return _row(pick.edge, pick.chance, pick.needs, text, pick.item.line.game, timezone)


def _row(
    edge: float | None, chance: float, needs: float | None, pick: str, game: Game, timezone: ZoneInfo
) -> str:
    teams = f"{game.away_team.split()[-1]} at {game.home_team.split()[-1]}"
    numbers = (f"{edge:+.1%}" if edge is not None else "-", f"{chance:.1%}", f"{needs:.1%}" if needs else "-")
    return "{:>6}  {:>6}  {:>6}  ".format(*numbers) + f"{pick} ({teams}, {_time(game, timezone)})"


def _pick(offer: BookPrice | AppPrice, side: str, stat: str) -> str:
    return f"{offer.player} {side.upper()} {plain(offer.line)} {STAT_NAMES[stat]}"


def minutes_old(now: datetime, price: BookPrice) -> int:
    return max(round((now - price.priced_at).total_seconds() / 60), 0)


def book_bet(bet: RatedBet, timezone: ZoneInfo) -> str:
    return (
        f"{seller(bet.key.seller)}: {_pick(bet.price, bet.side, bet.key.prop.stat)} at {bet.odds:+d}, "
        f"edge {bet.value:+.1%} (fair chance {bet.probability:.1%}; "
        f"{seller(bet.fair.seller)}'s price was {minutes_old(bet.price.read_at, bet.fair)} min old; "
        f"{_game(bet.price.game, timezone)})"
    )


def _game(game: Game, timezone: ZoneInfo) -> str:
    return f"{game.away_team} at {game.home_team}, {_time(game, timezone)}"


def _time(game: Game, timezone: ZoneInfo) -> str:
    return f"{game.starts_at.astimezone(timezone):%a %-I:%M %p}"


def _different(item: DifferentLine) -> str:
    fair = ", ".join(f"{plain(line.line)} (over {line.over:+d}, under {line.under:+d})" for line in item.fair)
    return (
        f"  {item.offer.player} {STAT_NAMES[item.key.stat]}: {_offer(item.offer)}; "
        f"{seller(item.fair[0].seller)} {fair}"
    )


def _offer(offer: BookPrice | AppPrice) -> str:
    text = f"{seller(offer.seller)} {plain(offer.line)}"
    if isinstance(offer, BookPrice):
        sides = [f"{side} {price:+d}" for side in ("over", "under") if (price := offer.price(side))]
        return f"{text} ({', '.join(sides)})"
    return text


def _gap(item: DifferentLine) -> Decimal:
    return min(abs(item.offer.line - fair.line) for fair in item.fair)
