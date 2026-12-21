"""The half-time lag scan: catch a book's number moving during the break before Underdog follows.

Founder, 2026-12-20: a test of his theory that half-time is the best time to catch a lag. Underdog shows
nothing for a game in progress on its free read, so its numbers come from the founder's own signed-in Chrome,
copied by the add-on in extension/ to this program on the same computer. This program never signs in, never
clicks and never places anything.

What it does while it runs:
  - Reads ESPN's free scoreboard every 30 seconds to see which games are at half-time.
  - When a game is at half-time it asks the add-on for a fresh Underdog page, reads the books from The Odds
    API (1 credit for each stat type, each look), and saves both side by side in data/halftime/.
  - From the second look of a game on, it lists the lag plays: the Lag Play method of ../watch.py between two
    looks in a row. A book's main number moved further from Underdog's, no differing book moved back, the
    differing books all point the same way, and Underdog's number has not changed since the earlier look.
  - The add-on's "Scan now" button does one look of one game at once, half-time or not.

  .venv/bin/python lag_play/halftime/halftime.py [--every 180] [--markets a,b] [--books a,b]
      [--max-credits 150]
"""

import argparse
import json
import os
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from watch import NAME, clock, iso, lag_plays, main_numbers, num, when  # noqa: E402

from slip_scanner.comparison.text import STAT_NAMES  # noqa: E402
from slip_scanner.config import load_settings  # noqa: E402
from slip_scanner.matching import STATS, player_key, team_key  # noqa: E402

DATA = Path(os.environ.get("HALFTIME_DATA") or Path(__file__).resolve().parent.parent / "data" / "halftime")
PORT = 8765
ESPN = os.environ.get("HALFTIME_ESPN", "https://site.api.espn.com/apis/site/v2/sports")
ODDS = os.environ.get("HALFTIME_ODDS", "https://api.the-odds-api.com/v4")
SPORTS = {"basketball_nba": ("basketball/nba", "NBA"), "americanfootball_nfl": ("football/nfl", "NFL")}
MARKETS = {
    "basketball_nba": [
        "player_points",
        "player_rebounds",
        "player_assists",
        "player_points_rebounds_assists",
        "player_threes",
    ],
    "americanfootball_nfl": [
        "player_pass_yds",
        "player_rush_yds",
        "player_reception_yds",
        "player_receptions",
        "player_pass_completions",
    ],
}
BOOKS = ["pinnacle", "betrivers", "betmgm", "bovada", "hardrockbet", "betonlineag"]
FRESH = 60  # An Underdog copy older than this many seconds is not compared: its numbers may have changed.


def teams(home: str, away: str) -> str:
    """Two teams by their last words, the same for ESPN, the books and Underdog."""
    return "|".join(sorted((team_key(home), team_key(away))))


class Underdog:
    """What the add-on has copied from the founder's Chrome, kept as the newest number of each prop."""

    def __init__(self) -> None:
        self.players: dict[str, dict[str, Any]] = {}
        self.appearances: dict[str, dict[str, Any]] = {}
        self.games: dict[Any, dict[str, Any]] = {}
        self.lines: dict[str, dict[str, list[str]]] = {}  # game -> prop -> [number, since when]
        self.names: dict[str, str] = {}
        self.copied_at: datetime | None = None
        self.live = 0

    def take(self, board: dict[str, Any], now: datetime) -> int:
        """Keep one copied page. Returns how many props of games in progress it held."""
        self.players.update({p["id"]: p for p in board.get("players", [])})
        self.appearances.update({a["id"]: a for a in board.get("appearances", [])})
        self.games.update({g["id"]: g for g in board.get("games", [])})
        seen: dict[str, dict[str, list[str]]] = {}
        live = 0
        for item in board.get("over_under_lines", []):
            if item.get("status") == "suspended":
                continue
            stat = item["over_under"]["appearance_stat"]
            appearance = self.appearances.get(stat["appearance_id"])
            if appearance is None or appearance.get("match_type") != "Game":
                continue
            game = self.games.get(appearance["match_id"])
            player = self.players.get(appearance["player_id"])
            sport = next(
                (s for s, (_, sport_id) in SPORTS.items() if game and game.get("sport_id") == sport_id), None
            )
            if (
                game is None
                or player is None
                or sport is None
                or " @ " not in game.get("full_team_names_title", "")
            ):
                continue
            market = STATS[sport].get(stat["stat"])
            if market is None:
                continue
            away, home = game["full_team_names_title"].split(" @ ")
            name = f"{player['first_name']} {player['last_name']}".strip()
            prop = f"{player_key(name)}|{market}"
            self.names[prop] = name
            seen.setdefault(teams(home, away), {}).setdefault(prop, []).append(str(item["stat_value"]))
            live += bool(item.get("live_event"))
        for game_key, props in seen.items():
            kept = self.lines.setdefault(game_key, {})
            for prop, numbers in props.items():
                if len(numbers) != 1:  # Two numbers up for one prop: which is the main one is not known.
                    kept.pop(prop, None)
                elif prop not in kept or kept[prop][0] != numbers[0]:
                    kept[prop] = [numbers[0], iso(now)]
            for prop in [p for p in kept if p not in props]:
                del kept[prop]
        self.copied_at = now
        self.live = live
        return live


class Scanner:
    def __init__(self, args: argparse.Namespace, key: str) -> None:
        self.args = args
        self.key = key
        self.client = httpx.Client(timeout=30)
        self.underdog = Underdog()
        self.lock = threading.Lock()
        self.reload_wanted = False
        self.looks: dict[str, dict[str, Any]] = {}  # game -> the last look
        self.told: set[str] = set()
        self.credits = 0
        self.left: str | None = None
        self.board: list[dict[str, str]] = []  # games in progress, for the button
        self.seen: dict[str, Any] = {}
        DATA.mkdir(parents=True, exist_ok=True)

    def say(self, text: str) -> None:
        print(text, flush=True)

    def scoreboard(self) -> list[dict[str, str]]:
        """Every game ESPN shows as being played or at half-time."""
        found = []
        for sport, (path, _) in SPORTS.items():
            events = self.client.get(f"{ESPN}/{path}/scoreboard").json().get("events", [])
            for event in events:
                status = event["status"]["type"]
                if status.get("state") != "in" and status["name"] != "STATUS_HALFTIME":
                    continue
                sides = {
                    c["homeAway"]: c["team"]["displayName"] for c in event["competitions"][0]["competitors"]
                }
                found.append(
                    {
                        "sport": sport,
                        "name": f"{sides['away']} at {sides['home']}",
                        "game": teams(sides["home"], sides["away"]),
                        "state": "half-time"
                        if status["name"] == "STATUS_HALFTIME"
                        else status.get("shortDetail", "playing"),
                        "halftime": "yes" if status["name"] == "STATUS_HALFTIME" else "",
                    }
                )
        return found

    def books(self, game: dict[str, str]) -> dict[str, dict[str, str]] | None:
        """One read of the books for one game. Costs 1 credit for each stat type."""

        def api(path: str, params: dict[str, str]) -> Any:
            response = self.client.get(ODDS + path, params={"apiKey": self.key, **params})
            if response.status_code != 200:
                refused = response.text.replace(self.key, "***")[:200]
                self.say(f"The Odds API refused: {response.status_code} {refused}")
                return None
            self.credits += int(response.headers.get("x-requests-last") or 0)
            self.left = response.headers.get("x-requests-remaining")
            return response.json()

        events = api(f"/sports/{game['sport']}/events", {})
        event = next((e for e in events or [] if teams(e["home_team"], e["away_team"]) == game["game"]), None)
        if event is None:
            self.say(f"{game['name']}: The Odds API does not list this game.")
            return None
        markets = [m for m in self.args.markets.split(",") if m] or MARKETS[game["sport"]]
        data = api(
            f"/sports/{game['sport']}/events/{event['id']}/odds",
            {
                "markets": ",".join(markets),
                "bookmakers": ",".join(self.books_wanted),
                "oddsFormat": "american",
            },
        )
        if data is None:
            return None
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        (DATA / f"books-{game['game'].replace('|', '-')}-{stamp}.json").write_text(json.dumps(data))
        return main_numbers(data, self.books_wanted)

    @property
    def books_wanted(self) -> list[str]:
        return [b for b in self.args.books.split(",") if b] or BOOKS

    def look(self, game: dict[str, str]) -> str:
        """One look at one game: a fresh Underdog page, the books, and the lag plays since the look before."""
        if self.credits >= self.args.max_credits:
            return f"Not scanned: this run has used {self.credits} credits, its limit."
        asked = datetime.now(UTC)
        self.reload_wanted = True
        deadline = time.time() + 45
        while time.time() < deadline and not (self.underdog.copied_at and self.underdog.copied_at > asked):
            time.sleep(1)
        self.reload_wanted = False
        numbers = self.books(game)
        now = datetime.now(UTC)
        if numbers is None:
            return f"{game['name']}: the books could not be read."
        with self.lock:
            copied = self.underdog.copied_at
            age = (now - copied).total_seconds() if copied else None
            fresh = age is not None and age <= FRESH
            board = {prop: list(pair) for prop, pair in self.underdog.lines.get(game["game"], {}).items()}
        last = self.looks.get(game["game"])
        record = {
            "at": iso(now),
            "game": game["name"],
            "sport": game["sport"],
            "state": game["state"],
            "underdog_copied_at": iso(copied) if copied else None,
            "underdog_fresh": fresh,
            "underdog": {prop: pair[0] for prop, pair in board.items()} if fresh else {},
            "books": numbers,
        }
        with (DATA / f"looks-{now.strftime('%Y%m%d')}.jsonl").open("a") as log:
            log.write(json.dumps(record) + "\n")
        self.looks[game["game"]] = {"at": iso(now), "numbers": numbers}
        head = f"{clock(now)} ET, {game['name']} ({game['state']}): {len(numbers)} props at the books"
        if not fresh:
            why = "has never been copied" if age is None else f"was last copied {round(age)} seconds ago"
            text = f"{head}. Underdog {why}, so nothing was compared. Is the Underdog page open in Chrome?"
            self.say(text)
            return text
        both = [prop for prop in board if prop in numbers]
        head += f", {len(board)} on Underdog, {len(both)} on both."
        if not last:
            text = f"{head} First look of this game saved. Credits used {self.credits}, left {self.left}."
            self.say(text)
            return text
        still = {prop: line for prop, (line, since) in board.items() if when(since) <= when(last["at"])}
        new = []
        for play in lag_plays(last["numbers"], numbers, still):
            mark = f"{game['game']}|{play['prop']}|{play['side']}|{play['line']}|{play['moved']}"
            if mark in self.told:
                continue
            self.told.add(mark)
            key, market = play["prop"].split("|")
            new.append(
                f"  {self.underdog.names.get(play['prop'], key)} {STAT_NAMES.get(market, market)}: "
                f"{play['side'].upper()} {num(play['line'])} on Underdog. "
                f"Moved since {clock(when(last['at']))}: "
                + "; ".join(f"{NAME[book]} {num(was)} to {num(to)}" for book, was, to in play["moved"])
                + (
                    ". Also different, did not move: "
                    + "; ".join(f"{NAME[book]} {num(to)}" for book, to in play["others"])
                    if play["others"]
                    else ""
                )
                + "."
            )
        with (DATA / f"plays-{now.strftime('%Y%m%d')}.jsonl").open("a") as log:
            for line in new:
                log.write(json.dumps({"at": iso(now), "game": game["name"], "play": line.strip()}) + "\n")
        text = (
            f"{head} LAG PLAYS: {len(new)}.\n" + "\n".join(new)
            if new
            else f"{head} No lag play since the look before."
        ) + f"\nCredits used {self.credits}, left {self.left}."
        self.say(text)
        return text

    def watch(self) -> None:
        self.say(
            f"Half-time scan running. Books every {self.args.every} seconds at half-time, "
            f"at most {self.args.max_credits} credits. Open Underdog in Chrome and leave the tab open."
        )
        while True:
            try:
                self.board = self.scoreboard()
            except Exception as error:  # noqa: BLE001 - a failed free read is tried again at the next tick
                self.say(f"ESPN could not be read ({type(error).__name__}). Trying again.")
                self.board = []
            for game in self.board:
                last = self.looks.get(game["game"])
                due = (
                    not last or (datetime.now(UTC) - when(last["at"])).total_seconds() >= self.args.every - 5
                )
                if game["halftime"] and due:
                    self.look(game)
            if self.args.once:
                return
            time.sleep(30)


def serve(scanner: Scanner) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def answer(self, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
            if self.path == "/wanted":
                reload, scanner.reload_wanted = scanner.reload_wanted, False
                self.answer({"reload": reload})
            elif self.path == "/status":
                copied = scanner.underdog.copied_at
                age = (
                    "never"
                    if copied is None
                    else f"{round((datetime.now(UTC) - copied).total_seconds())} seconds ago"
                )
                self.answer(
                    {
                        "underdog_age": age,
                        "underdog_live_props": scanner.underdog.live,
                        "credits": scanner.credits,
                        "games": [{"name": g["name"], "state": g["state"]} for g in scanner.board],
                        "seen": scanner.seen,
                    }
                )
            else:
                self.answer({})

        def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            now = datetime.now(UTC)
            page = self.headers.get("X-Page", "")
            if self.path == "/underdog":
                try:
                    board = json.loads(body)
                    with scanner.lock:
                        live = scanner.underdog.take(board, now)
                    stamp = now.strftime("%Y%m%d-%H%M%S")
                    (DATA / f"underdog-{stamp}.json").write_bytes(body)
                    scanner.say(
                        f"{clock(now)} ET: Underdog copied, {len(board.get('over_under_lines', []))} lines, "
                        f"{live} of them in games being played."
                    )
                except (ValueError, KeyError, TypeError) as error:
                    scanner.say(
                        f"An Underdog page could not be read ({type(error).__name__} {error}). It is saved."
                    )
                    (DATA / f"underdog-unread-{now.strftime('%Y%m%d-%H%M%S')}.json").write_bytes(body)
                self.answer({})
            elif self.path == "/underdog-push":
                with (DATA / f"underdog-push-{now.strftime('%Y%m%d')}.jsonl").open("a") as log:
                    log.write(json.dumps({"at": iso(now), "message": body.decode(errors="replace")}) + "\n")
                self.answer({})
            elif self.path == "/seen":
                scanner.seen[page] = json.loads(body or b"{}")
                self.answer({})
            elif self.path == "/scan":
                wanted = json.loads(body or b"{}").get("game")
                game = next((g for g in scanner.board if g["name"] == wanted), None)
                self.answer(
                    {"said": scanner.look(game) if game else "That game is not being played right now."}
                )
            else:
                self.answer({})

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--every", type=int, default=180)
    parser.add_argument("--markets", default="")
    parser.add_argument("--books", default="")
    parser.add_argument("--max-credits", type=int, default=150)
    parser.add_argument(
        "--once", action="store_true", help="One pass over the scoreboard, then stop. For checks."
    )
    args = parser.parse_args()
    secret = load_settings().odds_api_key
    key = secret.get_secret_value() if hasattr(secret, "get_secret_value") else secret
    scanner = Scanner(args, key)
    serve(scanner)
    try:
        scanner.watch()
    except KeyboardInterrupt:
        scanner.say(f"Stopped. Credits used by this run: {scanner.credits}.")
    return 0


if __name__ == "__main__":
    sys.exit(run())
