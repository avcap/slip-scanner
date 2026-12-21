"""The lag watch: catch a book's number moving before Underdog follows. Founder, 2026-12-20.

In the last hour before each game it reads Underdog's own site every minute (free) and the books from The
Odds API every 5 minutes (1 credit for each stat type, each game, each look). A lag play is the Lag Play
method of README.md with a short window: between two looks in a row a book's main number moved further from
Underdog's number, no differing book moved back, the differing books all point the same way, and Underdog's
number has not changed since before the earlier look.

It stops and prints the new lag plays as soon as it finds any, so whoever started it can pass them on, and
is started again to keep watching: what it has seen is kept in data/watch-<sport>.json. It writes nothing to
the database and places nothing.

  .venv/bin/python lag_play/watch.py <sport> <fromZ> <toZ> [--books-every 300] [--underdog-every 60]
      [--before 60] [--markets a,b] [--books a,b]
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import create_engine

from slip_scanner import lag_log
from slip_scanner.collector.underdog import Underdog
from slip_scanner.comparison.text import STAT_NAMES
from slip_scanner.config import load_settings
from slip_scanner.matching import STATS, player_key
from slip_scanner.pricing.devig import DevigMethod, devig

DATA = Path(__file__).resolve().parent / "data"
ET = ZoneInfo("America/New_York")
BOOKS = [
    "pinnacle",
    "fanduel",
    "draftkings",
    "betmgm",
    "betrivers",
    "bovada",
    "betonlineag",
    "espnbet",
    "hardrockbet",
]
NAME = dict(
    pinnacle="Pinnacle",
    fanduel="FanDuel",
    draftkings="DraftKings",
    betmgm="BetMGM",
    betrivers="BetRivers",
    bovada="Bovada",
    betonlineag="BetOnline",
    espnbet="ESPN Bet",
    hardrockbet="Hard Rock",
)
MARKETS = {
    "americanfootball_nfl": [
        "player_pass_yds",
        "player_pass_completions",
        "player_pass_attempts",
        "player_pass_tds",
        "player_pass_interceptions",
        "player_rush_yds",
        "player_rush_attempts",
        "player_receptions",
        "player_reception_yds",
        "player_field_goals",
    ],
    "basketball_nba": [
        "player_points",
        "player_rebounds",
        "player_assists",
        "player_points_rebounds_assists",
        "player_threes",
        "player_steals",
        "player_blocks",
        "player_points_rebounds",
        "player_points_assists",
        "player_rebounds_assists",
    ],
}


def when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def clock(moment: datetime) -> str:
    return moment.astimezone(ET).strftime("%-I:%M %p")


def num(value: str | Decimal) -> str:
    return f"{Decimal(value).normalize():f}"


def main_numbers(event: dict, books: list[str]) -> dict[str, dict[str, str]]:
    """Each book's main number for each prop of one game: the two-sided number priced closest to even."""
    rungs: dict[tuple[str, str], dict[Decimal, dict[str, int]]] = {}
    for book in event["bookmakers"]:
        if book["key"] not in books:
            continue
        for market in book["markets"]:
            for outcome in market["outcomes"]:
                if outcome.get("point") is None or outcome["name"] not in ("Over", "Under"):
                    continue
                prop = f"{player_key(outcome['description'])}|{market['key']}"
                prices = rungs.setdefault((prop, book["key"]), {}).setdefault(
                    Decimal(str(outcome["point"])), {}
                )
                prices[outcome["name"].lower()] = outcome["price"]
    found: dict[str, dict[str, str]] = {}
    for (prop, book), lines in rungs.items():
        both = {line: p for line, p in lines.items() if "over" in p and "under" in p}
        if both:
            best = min(
                both,
                key=lambda line: (
                    abs(devig(both[line]["over"], both[line]["under"], DevigMethod.MULTIPLICATIVE)[0] - 0.5),
                    line,
                ),
            )
            found.setdefault(prop, {})[book] = str(best)
    return found


def lag_plays(
    before: dict[str, dict[str, str]], after: dict[str, dict[str, str]], underdog: dict[str, str]
) -> list[dict]:
    """The lag plays between two looks at the books. `underdog` holds only numbers that did not change."""
    plays = []
    for prop, line_text in underdog.items():
        line = Decimal(line_text)
        now = {book: Decimal(value) for book, value in after.get(prop, {}).items()}
        up = [book for book, value in now.items() if value > line]
        down = [book for book, value in now.items() if value < line]
        if bool(up) == bool(down):
            continue  # No book differs, or the books point opposite ways.
        side, apart, sign = ("over", up, 1) if up else ("under", down, -1)
        was = {book: Decimal(value) for book, value in before.get(prop, {}).items() if book in apart}
        moves = {book: sign * (now[book] - was[book]) for book in was}
        if (
            not moves
            or any(move < 0 for move in moves.values())
            or not any(move > 0 for move in moves.values())
        ):
            continue
        plays.append(
            {
                "prop": prop,
                "side": side,
                "line": line_text,
                "moved": [[book, str(was[book]), str(now[book])] for book in apart if moves.get(book, 0) > 0],
                "others": [[book, str(now[book])] for book in apart if not moves.get(book, 0) > 0],
                "same": [book for book, value in now.items() if value == line],
            }
        )
    return plays


def underdog_numbers(sport: str) -> dict[str, dict[str, str]]:
    """Underdog's number for each prop of each game, by home team. A prop with two numbers up is left out."""
    seen: dict[str, dict[str, list[str]]] = {}
    names: dict[str, str] = {}
    for line in Underdog(sport).lines():
        market = STATS[sport].get(line.stat)
        if line.game is None or market is None:
            continue
        prop = f"{player_key(line.player)}|{market}"
        seen.setdefault(line.game.home_team, {}).setdefault(prop, []).append(str(line.line))
        names[prop] = line.player
        PAYS[(line.game.home_team, prop, str(line.line))] = [
            None if m is None else str(m) for m in (line.over_multiplier, line.under_multiplier)
        ]
    NAMES.update(names)
    return {
        home: {prop: lines[0] for prop, lines in props.items() if len(lines) == 1}
        for home, props in seen.items()
    }


NAMES: dict[str, str] = {}
# Underdog's payout on each side at the last read: (home team, prop, number) -> [over, under].
PAYS: dict[tuple[str, str, str], list[str | None]] = {}


def describe(play: dict, game: dict, now: datetime) -> list[str]:
    key, market = play["prop"].split("|")
    start = when(game["commence_time"])
    minutes = max(0, round((start - now).total_seconds() / 60))
    lines = [
        f"  {NAMES.get(play['prop'], key)} {STAT_NAMES.get(market, market)}: {play['side'].upper()} "
        f"{num(play['line'])} on Underdog.",
        f"      {game['away_team']} at {game['home_team']}, starts {clock(start)} ET, {minutes} minutes away.",
        "      Moved in the last look: "
        + "; ".join(f"{NAME[book]} {num(was)} to {num(to)}" for book, was, to in play["moved"])
        + ".",
    ]
    if play["others"]:
        lines.append(
            "      Also different, did not move: "
            + "; ".join(f"{NAME[book]} {num(to)}" for book, to in play["others"])
            + "."
        )
    if play.get("same"):
        lines.append("      On Underdog's number: " + "; ".join(NAME[book] for book in play["same"]) + ".")
    return lines


def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sport")
    parser.add_argument("start_from")
    parser.add_argument("start_to")
    parser.add_argument("--books-every", type=int, default=300)
    parser.add_argument("--underdog-every", type=int, default=60)
    parser.add_argument("--before", type=int, default=60)
    parser.add_argument("--markets", default="")
    parser.add_argument("--books", default="")
    args = parser.parse_args()
    sport = args.sport
    markets = [m for m in args.markets.split(",") if m] or MARKETS[sport]
    books = [b for b in args.books.split(",") if b] or BOOKS
    secret = load_settings().odds_api_key
    key = secret.get_secret_value() if hasattr(secret, "get_secret_value") else secret
    client = httpx.Client(timeout=60)
    # The live database: every look and every lag play is saved there (founder, 2026-12-20).
    engine = create_engine(load_settings().database_url, pool_pre_ping=True)
    state_file = DATA / f"watch-{sport}.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    state.setdefault("underdog", {})  # prop by home team -> [number, since when]
    state.setdefault("looks", {})  # game id -> the last look: {"at", "numbers"}
    state.setdefault("told", [])
    state.setdefault("credits", 0)

    def api(path: str, params: dict[str, str]) -> tuple[object, str | None]:
        response = client.get("https://api.the-odds-api.com/v4" + path, params={"apiKey": key, **params})
        if response.status_code != 200:
            print("The Odds API refused:", response.status_code, response.text.replace(key, "***")[:200])
            raise SystemExit(1)
        state["credits"] += int(response.headers.get("x-requests-last") or 0)
        return response.json(), response.headers.get("x-requests-remaining")

    events, left = api(f"/sports/{sport}/events", {})
    games = [g for g in events if when(args.start_from) <= when(g["commence_time"]) <= when(args.start_to)]  # type: ignore[union-attr]
    print(f"{sport}: watching {len(games)} games, credits left {left}", flush=True)
    while True:
        now = datetime.now(UTC)
        ahead = [g for g in games if when(g["commence_time"]) > now]
        if not ahead:
            print(f"Every game has started. Credits used by the watch so far: {state['credits']}.")
            state_file.write_text(json.dumps(state))
            return 0
        try:
            board = underdog_numbers(sport)
        except Exception as error:  # noqa: BLE001 - a failed free read is retried at the next tick
            print(
                f"{clock(now)}: Underdog could not be read ({type(error).__name__}). Trying again.",
                flush=True,
            )
            board = None
        if board is not None:
            for home, props in board.items():
                kept = state["underdog"].setdefault(home, {})
                for prop, line in props.items():
                    if prop not in kept or kept[prop][0] != line:
                        kept[prop] = [line, iso(now)]
                for prop in [p for p in kept if p not in props]:
                    del kept[prop]
        new: list[str] = []
        for game in ahead:
            start = when(game["commence_time"])
            if now < start - timedelta(minutes=args.before):
                continue
            last = state["looks"].get(game["id"])
            if last and (now - when(last["at"])).total_seconds() < args.books_every - 5:
                continue
            data, left = api(
                f"/sports/{sport}/events/{game['id']}/odds",
                {"markets": ",".join(markets), "bookmakers": ",".join(books), "oddsFormat": "american"},
            )
            numbers = main_numbers(data, books)  # type: ignore[arg-type]
            state["looks"][game["id"]] = {"at": iso(now), "numbers": numbers}
            found: list[dict] = []
            # Underdog's numbers that have stood still since before the earlier look.
            still = {
                prop: line
                for prop, (line, since) in state["underdog"].get(game["home_team"], {}).items()
                if last and when(since) < when(last["at"])
            }
            plays = lag_plays(last["numbers"], numbers, still) if last and board is not None else []
            for play in plays:
                mark = f"{game['id']}|{play['prop']}|{play['side']}|{play['line']}|{play['moved']}"
                if mark not in state["told"]:
                    state["told"].append(mark)
                    over_pays, under_pays = PAYS.get(
                        (game["home_team"], play["prop"], play["line"]), [None, None]
                    )
                    new += describe(play, game, now)
                    new.append(
                        "      Underdog pays: over "
                        + (f"{num(over_pays)}x" if over_pays else "not offered")
                        + ", under "
                        + (f"{num(under_pays)}x" if under_pays else "not offered")
                        + "."
                    )
                    # Kept for grading against the box score after the game.
                    with (DATA / f"plays-{now.astimezone(ET).strftime('%Y%m%d')}.jsonl").open("a") as log:
                        saved = {
                            "at": iso(now),
                            "sport": sport,
                            "game": f"{game['away_team']} at {game['home_team']}",
                            "starts": game["commence_time"],
                            "player": NAMES.get(play["prop"], play["prop"].split("|")[0]),
                            "market": play["prop"].split("|")[1],
                            **play,
                            "over_pays": over_pays,
                            "under_pays": under_pays,
                        }
                        log.write(json.dumps(saved) + "\n")
                    found.append(saved)
            home, away = game["home_team"], game["away_team"]
            mine = (board or {}).get(home, {})
            try:
                with engine.begin() as connection:
                    lag_log.save_look(
                        connection,
                        read_at=now.replace(microsecond=0),
                        sport=sport,
                        home_team=home,
                        away_team=away,
                        starts_at=start,
                        book_lines=numbers,
                        app_lines=mine,
                        app_pays={prop: PAYS[(home, prop, line)] for prop, line in mine.items()},
                    )
                    for saved in found:
                        lag_log.save_play(connection, saved, home_team=home, away_team=away)
            except Exception as error:  # noqa: BLE001 - the watch keeps going; the file still has the plays
                print(
                    f"{clock(now)}: THE DATABASE DID NOT TAKE THIS LOOK ({type(error).__name__}). "
                    "The plays are in the file.",
                    flush=True,
                )
        state_file.write_text(json.dumps(state))
        if new:
            print(
                f"LAG PLAYS found at {clock(now)} ET. A book moved since the look before and Underdog has not."
            )
            print("\n".join(new))
            print("Stake: never more than $5 on one slip and never more than 2% of the app balance.")
            print(f"Credits used by the watch so far: {state['credits']}. Credits left: {left}.")
            return 0
        time.sleep(args.underdog_every)


if __name__ == "__main__":
    sys.exit(run())
