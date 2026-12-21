"""The half-time lag scan: catch a book's number moving during the break before Underdog follows.

Founder, 2026-12-20: a test of his theory that half-time is the best time to catch a lag. Underdog shows
nothing for a game in progress on its free read, so its numbers come from the founder's own signed-in Chrome,
copied by the add-on in extension/ to this program on the same computer. This program never signs in, never
clicks and never places anything.

What it does while it runs:
  - Reads ESPN's free scoreboard every 30 seconds to see which games are at half-time.
  - When a game is at half-time it has the add-on show that game's own Underdog page in one tab, because
    Underdog shows the props of a game in progress one game a page, and waits for the copy. Then it reads the
    books from The Odds API (1 credit for each stat type, each look) and saves both side by side in
    data/halftime/. With no fresh copy of that game the books are not read and nothing is spent.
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
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from watch import ET, NAME, clock, iso, lag_plays, main_numbers, num, when  # noqa: E402

from slip_scanner.comparison.text import STAT_NAMES  # noqa: E402
from slip_scanner.config import load_settings  # noqa: E402
from slip_scanner.matching import STATS, player_key, team_key  # noqa: E402

DATA = Path(os.environ.get("HALFTIME_DATA") or Path(__file__).resolve().parent.parent / "data" / "halftime")
PORT = int(os.environ.get("HALFTIME_PORT") or 8765)  # The add-on only knows 8765. Another port is for checks.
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
FRESH = 60  # A copy of a game's props older than this many seconds is not compared: they may have changed.
WAIT = 45  # How many seconds a look waits for the add-on to bring a page.
# The address of a game's own page on Underdog, after the site's name. Seen in the founder's tab for an NBA
# game. The NFL is taken to have the same form (founder, 2026-12-20): not yet seen.
GAME_PAGE = "/pick-em/higher-lower/all/{sport}?match_id={match}&match_type=Game"
# The add-on this program expects in Chrome: one loaded before a change does not know how to show a game.
ADDON = json.loads((Path(__file__).resolve().parent / "extension" / "manifest.json").read_text())["version"]


def teams(home: str, away: str) -> str:
    """Two teams by their last words, the same for ESPN, the books and Underdog."""
    return "|".join(sorted((team_key(home), team_key(away))))


def day(start: str) -> str:
    """The New York date a game starts on. Two teams and this date are one game, as in matching.game_key:
    Underdog and the books list a later game of the same two teams days ahead (founder, 2026-12-21)."""
    return when(start).astimezone(ET).date().isoformat()


def rows(section: Any) -> list[dict[str, Any]]:
    """One section of a copied page. Underdog sends it as a list, or as a dictionary with each row under its
    id: then the rows are the dictionary's values (founder, 2026-12-20)."""
    found = section.values() if isinstance(section, dict) else section if isinstance(section, list) else []
    return [row for row in found if isinstance(row, dict)]


def sides(game: dict[str, Any]) -> tuple[str, str] | None:
    """The home and the away team of one of Underdog's games, which it titles "away @ home"."""
    parts = str(game.get("full_team_names_title") or "").split(" @ ")
    return (parts[1], parts[0]) if len(parts) == 2 else None


class Underdog:
    """What the add-on has copied from the founder's Chrome, kept game by game under Underdog's own id."""

    def __init__(self) -> None:
        self.players: dict[str, dict[str, Any]] = {}
        self.appearances: dict[str, dict[str, Any]] = {}
        self.games: dict[str, dict[str, Any]] = {}
        self.lines: dict[str, dict[str, list[str]]] = {}  # game -> prop -> [number, since when]
        self.copied: dict[str, datetime] = {}  # game -> when its props were last copied
        self.names: dict[str, str] = {}
        self.copied_at: datetime | None = None  # The newest page read, of whichever games.
        self.live = 0

    def take(self, board: dict[str, Any], now: datetime) -> int:
        """Keep one copied page. Returns how many props of games in progress it held.

        The page replaces what was held of each game it shows props of, and of no other game (founder,
        2026-12-20: only the newest page of a game counts). Each game has its own time of copying.
        """
        self.players.update({str(p["id"]): p for p in rows(board.get("players"))})
        self.appearances.update({str(a["id"]): a for a in rows(board.get("appearances"))})
        self.games.update({str(g["id"]): g for g in rows(board.get("games"))})
        seen: dict[str, dict[str, list[str]]] = {}
        live = 0
        for item in rows(board.get("over_under_lines")):
            if item.get("status") == "suspended":
                continue
            stat = item["over_under"]["appearance_stat"]
            appearance = self.appearances.get(str(stat["appearance_id"]))
            if appearance is None or appearance.get("match_type") != "Game":
                continue
            match = str(appearance.get("match_id"))
            game = self.games.get(match)
            player = self.players.get(str(appearance.get("player_id")))
            sport = next(
                (s for s, (_, sport_id) in SPORTS.items() if game and game.get("sport_id") == sport_id), None
            )
            if game is None or player is None or sport is None or sides(game) is None:
                continue
            market = STATS[sport].get(stat["stat"])
            if market is None:
                continue
            name = f"{player['first_name']} {player['last_name']}".strip()
            prop = f"{player_key(name)}|{market}"
            self.names[prop] = name
            seen.setdefault(match, {}).setdefault(prop, []).append(str(item["stat_value"]))
            live += bool(item.get("live_event"))
        for match, props in seen.items():
            kept = self.lines.setdefault(match, {})
            for prop, numbers in props.items():
                if len(numbers) != 1:  # Two numbers up for one prop: which is the main one is not known.
                    kept.pop(prop, None)
                elif prop not in kept or kept[prop][0] != numbers[0]:
                    kept[prop] = [numbers[0], iso(now)]
            for prop in [p for p in kept if p not in props]:
                del kept[prop]
            self.copied[match] = now
        self.copied_at = now
        self.live = live
        return live

    def match(self, game: dict[str, str]) -> str | None:
        """Underdog's own id of a game ESPN shows: the same sport, two teams and New York date. None while
        no copied page has named that game."""
        found = []
        for match, listed in self.games.items():
            pair = sides(listed)
            if pair is None or listed.get("sport_id") != SPORTS[game["sport"]][1]:
                continue
            try:
                same = teams(*pair) == game["game"] and day(str(listed.get("scheduled_at"))) == game["day"]
            except ValueError:  # A start time that is not a time: not this game.
                continue
            if same:
                found.append(match)
        return found[0] if len(found) == 1 else None


class Scanner:
    def __init__(self, args: argparse.Namespace, key: str) -> None:
        self.args = args
        self.key = key
        self.client = httpx.Client(timeout=30)
        self.underdog = Underdog()
        self.lock = threading.Lock()
        self.looking = threading.Lock()  # One look at a time: the tab shows one game's page.
        self.want: dict[str, Any] | None = None  # What the add-on is to do with the Underdog tab.
        self.asked_at: datetime | None = None  # When the add-on last asked what is wanted.
        self.handed_at: datetime | None = None  # When it was last handed something to do.
        self.addon: str | None = None  # The version the add-on says it is.
        self.pages = 0
        self.looks: dict[str, dict[str, Any]] = {}  # game -> the last look that read the books
        self.tried: dict[str, datetime] = {}  # game -> when its last look ended, books read or not
        self.told: set[str] = set()
        self.credits = 0
        self.left: str | None = None
        self.board: list[dict[str, str]] = []  # games in progress, for the button
        self.seen: dict[str, Any] = {}
        DATA.mkdir(parents=True, exist_ok=True)

    def say(self, text: str) -> None:
        print(text, flush=True)

    def page(self, body: bytes, address: str, tab: str) -> None:
        """One page the add-on copied: read it, then save it, read or not, with the address it came from."""
        now = datetime.now(UTC)
        board: Any = None
        live, why = 0, ""
        try:
            board = json.loads(body)
            with self.lock:
                live = self.underdog.take(board, now)
        except Exception as error:  # noqa: BLE001 - whatever is wrong with a page, it is saved and said
            why = f"{type(error).__name__} {error}"
        lines = len(rows(board.get("over_under_lines"))) if isinstance(board, dict) else 0
        with self.lock:  # Pages arrive several a second: each gets its own number, so none is written over.
            self.pages += 1
            unread = "unread-" if why else ""
            name = f"underdog-{unread}{now.strftime('%Y%m%d-%H%M%S')}-{self.pages:04d}.json"
            (DATA / name).write_bytes(body)
            with (DATA / f"pages-{now.strftime('%Y%m%d')}.jsonl").open("a") as log:
                note = {
                    "at": iso(now),
                    "file": name,
                    "address": address,
                    "tab": tab,
                    "type": board.get("content_type") if isinstance(board, dict) else None,
                    "read": not why,
                    "why_not": why,
                    "lines": lines,
                    "live": live,
                }
                log.write(json.dumps(note) + "\n")
        if why:
            self.say(f"An Underdog page could not be read ({why}). It is saved as {name}.")
        else:
            self.say(
                f"{clock(now)} ET: Underdog copied, {lines} lines, {live} of them in games being played."
            )

    def wanted(self, version: str | None) -> dict[str, Any]:
        """The add-on asks this from each Underdog tab every 10 seconds. What is wanted is handed out once."""
        with self.lock:
            want, self.want = self.want, None
            self.asked_at = datetime.now(UTC)
            self.addon = version
            if want:
                self.handed_at = self.asked_at
        return want or {}

    def wait(self, want: dict[str, Any], arrived: Callable[[], bool]) -> None:
        """Leave something for the add-on to do with the Underdog tab, and wait for the page it brings."""
        with self.lock:
            self.want = want
        deadline = time.time() + WAIT
        while time.time() < deadline and not arrived():
            time.sleep(1)
        with self.lock:
            self.want = None

    def bring(self, game: dict[str, str]) -> str | None:
        """Have the add-on show the game's own Underdog page and wait for its copy. Returns Underdog's id of
        the game, or None when no copied page has named the game."""
        match = self.underdog.match(game)
        if match is None:  # A fresh copy of whatever page is open may name the game.
            self.wait({"reload": True}, lambda: self.underdog.match(game) is not None)
            match = self.underdog.match(game)
            if match is None:
                return None
        asked = datetime.now(UTC)
        page = GAME_PAGE.format(sport=SPORTS[game["sport"]][1], match=match)
        self.wait({"open": page, "match_id": match}, lambda: self.underdog.copied.get(match, asked) > asked)
        return match

    def held(self, match: str | None) -> tuple[datetime | None, float | None, dict[str, list[str]]]:
        """Underdog's props of one game: when they were copied, how many seconds ago, and the props."""
        with self.lock:
            copied = self.underdog.copied.get(match) if match else None
            board = {prop: list(pair) for prop, pair in self.underdog.lines.get(match or "", {}).items()}
        age = (datetime.now(UTC) - copied).total_seconds() if copied else None
        return copied, age, board

    def silent(self, began: datetime, match: str | None, game: dict[str, str]) -> str:
        """Why no fresh copy of a game came, as far as this program can tell."""
        if self.asked_at is None:
            return (
                "The add-on has never asked the scanner anything. Is Underdog open in Chrome, with the "
                "add-on switched on? Reload the Underdog tab once."
            )
        if self.asked_at < began:
            ago = round((datetime.now(UTC) - self.asked_at).total_seconds())
            return f"The add-on last asked the scanner {ago} seconds ago. Reload the Underdog tab once."
        if self.addon != ADDON:
            return (
                f"The add-on in Chrome is not this program's add-on (it says {self.addon or 'no version'}, "
                f"expected {ADDON}). Press its reload arrow at chrome://extensions, then reload the "
                "Underdog tab."
            )
        if match is None:
            return (
                "Underdog has not named this game on any page it copied. Open Underdog's "
                f"{SPORTS[game['sport']][1]} page in Chrome once."
            )
        if self.handed_at is None or self.handed_at < began:
            return "The add-on asked, and was not told to show the game's page. That should not happen."
        return (
            f"The add-on was told at {self.handed_at.astimezone(ET).strftime('%-I:%M:%S %p')} to show the "
            "game's page, and no props of this game came back."
        )

    def record(
        self,
        now: datetime,
        game: dict[str, str],
        match: str | None,
        copied: datetime | None,
        underdog: dict[str, str] | None,
        numbers: dict[str, dict[str, str]] | None,
    ) -> None:
        """One line of looks-<date>.jsonl. `underdog` is None when the copy was not fresh, `numbers` when
        the books were not read."""
        record = {
            "at": iso(now),
            "game": game["name"],
            "sport": game["sport"],
            "state": game["state"],
            "underdog_game": match,
            "underdog_copied_at": iso(copied) if copied else None,
            "underdog_fresh": underdog is not None,
            "underdog": underdog or {},
            "books_read": numbers is not None,
            "books": numbers or {},
        }
        with (DATA / f"looks-{now.strftime('%Y%m%d')}.jsonl").open("a") as log:
            log.write(json.dumps(record) + "\n")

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
                        "day": day(event["date"]),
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
        event = next(
            (
                e
                for e in events or []
                if teams(e["home_team"], e["away_team"]) == game["game"]
                and day(e["commence_time"]) == game["day"]
            ),
            None,
        )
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
        """One look at one game: its own Underdog page, fresh, then the books, and the lag plays since the
        look before."""
        with self.looking:
            if self.credits >= self.args.max_credits:
                return f"Not scanned: this run has used {self.credits} credits, its limit."
            try:
                return self.one_look(game)
            finally:
                self.tried[game["game"]] = datetime.now(UTC)

    def one_look(self, game: dict[str, str]) -> str:
        began = datetime.now(UTC)
        match = self.bring(game)
        copied, age, board = self.held(match)
        if age is None or age > FRESH:  # Founder, 2026-12-20: no fresh copy, no read of the books.
            now = datetime.now(UTC)
            self.record(now, game, match, copied, None, None)
            text = (
                f"{clock(now)} ET, {game['name']} ({game['state']}): no fresh Underdog copy of this game, "
                f"so the books were not read and nothing was spent. {self.silent(began, match, game)}"
            )
            self.say(text)
            return text
        numbers = self.books(game)
        now = datetime.now(UTC)
        if numbers is None:
            return f"{game['name']}: the books could not be read."
        copied, age, board = self.held(match)
        fresh = age is not None and age <= FRESH
        last = self.looks.get(game["game"])
        self.record(
            now, game, match, copied, {p: pair[0] for p, pair in board.items()} if fresh else None, numbers
        )
        self.looks[game["game"]] = {"at": iso(now), "numbers": numbers}
        head = f"{clock(now)} ET, {game['name']} ({game['state']}): {len(numbers)} props at the books"
        if not fresh:
            text = (
                f"{head}. Underdog's copy of this game was {round(age or 0)} seconds old by then, "
                "so nothing was compared."
            )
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
            f"at most {self.args.max_credits} credits. Open Underdog in Chrome and leave a tab on it: "
            "at half-time the add-on shows the game's own page in one Underdog tab."
        )
        while True:
            try:
                self.board = self.scoreboard()
            except Exception as error:  # noqa: BLE001 - a failed free read is tried again at the next tick
                self.say(f"ESPN could not be read ({type(error).__name__}). Trying again.")
                self.board = []
            for game in self.board:
                last = self.tried.get(game["game"])
                due = not last or (datetime.now(UTC) - last).total_seconds() >= self.args.every - 5
                if game["halftime"] and due:
                    self.look(game)
            if self.args.once:
                return
            time.sleep(30)


def serve(scanner: Scanner, port: int = PORT) -> ThreadingHTTPServer:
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
            asked = urlsplit(self.path)
            if asked.path == "/wanted":
                self.answer(scanner.wanted(parse_qs(asked.query).get("v", [None])[0]))
            elif asked.path == "/status":
                now = datetime.now(UTC)

                def ago(moment: datetime | None) -> str:
                    return (
                        "never" if moment is None else f"{round((now - moment).total_seconds())} seconds ago"
                    )

                self.answer(
                    {
                        "underdog_age": ago(scanner.underdog.copied_at),
                        "underdog_live_props": scanner.underdog.live,
                        "addon_asked": ago(scanner.asked_at),
                        "addon_version": scanner.addon,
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
                scanner.page(body, page, self.headers.get("X-Tab", ""))
                self.answer({})
            elif self.path == "/underdog-push":
                with (DATA / f"underdog-push-{now.strftime('%Y%m%d')}.jsonl").open("a") as log:
                    log.write(json.dumps({"at": iso(now), "message": body.decode(errors="replace")}) + "\n")
                self.answer({})
            elif self.path == "/seen":
                scanner.seen[page] = json.loads(body or b"{}")
                self.answer({})
            elif self.path == "/did":  # The add-on says what it did with which tab.
                did = json.loads(body or b"{}")
                scanner.say(
                    f"{clock(now)} ET: the add-on {'reloaded' if did.get('did') == 'reload' else 'pointed'} "
                    f"the tab {did.get('tab')}" + (f" to {did['to']}." if did.get("to") else ".")
                )
                self.answer({})
            elif self.path == "/scan":
                wanted = json.loads(body or b"{}").get("game")
                game = next((g for g in scanner.board if g["name"] == wanted), None)
                self.answer(
                    {"said": scanner.look(game) if game else "That game is not being played right now."}
                )
            else:
                self.answer({})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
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
