"""The half-time lag scan, with made-up Underdog pages, a made-up add-on and made-up books."""

import json
import shutil
import subprocess
import sys
import urllib.request
from argparse import Namespace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

HALFTIME = Path(__file__).parents[1] / "lag_play" / "halftime"
sys.path.insert(0, str(HALFTIME))

import halftime  # noqa: E402

T0 = datetime(2026, 12, 21, 1, 6, 14, tzinfo=UTC)
JAZZ = {
    "id": 212279,
    "sport_id": "NBA",
    "full_team_names_title": "Utah Jazz @ Cleveland Cavaliers",
    "scheduled_at": "2026-12-20T23:00:00Z",
}
HAWKS = {
    "id": 212281,
    "sport_id": "NBA",
    "full_team_names_title": "Oklahoma City Thunder @ Atlanta Hawks",
    "scheduled_at": "2026-12-21T00:00:00Z",
}
# The same two teams twice: Monday and Wednesday evening in New York.
HEAT_MONDAY = {
    "id": 212289,
    "sport_id": "NBA",
    "full_team_names_title": "Chicago Bulls @ Miami Heat",
    "scheduled_at": "2026-12-22T00:30:00Z",
}
HEAT_WEDNESDAY = {**HEAT_MONDAY, "id": 212302, "scheduled_at": "2026-12-24T00:30:00Z"}
ESPN_JAZZ = {
    "sport": "basketball_nba",
    "name": "Utah Jazz at Cleveland Cavaliers",
    "game": "cavaliers|jazz",
    "day": "2026-12-20",
    "state": "half-time",
    "halftime": "yes",
}
JAZZ_PAGE = "/pick-em/higher-lower/all/NBA?match_id=212279&match_type=Game"


def prop(player, value, *, game=212279, stat="points", status="active", live=True):
    return {"player": player, "game": game, "stat": stat, "value": value, "status": status, "live": live}


def team_line(game):
    """A line of a team, such as its spread: its appearance names no player."""
    return {"player": None, "game": game, "stat": "spread", "value": "-2.5", "status": "active", "live": True}


def underdog_page(lines, *, games=(JAZZ,), keyed=False, kind=None):
    """A page as Underdog sends it: each section a list, or (keyed) a dictionary with each row by its id."""
    players, appearances, rows = {}, {}, []
    for number, line in enumerate(lines):
        appearance = f"a-{line['player']}-{line['game']}"
        appearances[appearance] = {"id": appearance, "match_id": line["game"], "match_type": "Game"}
        if line["player"]:
            first, last = line["player"].split(" ", 1)
            players[line["player"]] = {"id": f"p-{line['player']}", "first_name": first, "last_name": last}
            appearances[appearance]["player_id"] = f"p-{line['player']}"
        rows.append(
            {
                "id": f"l-{number}",
                "status": line["status"],
                "stat_value": line["value"],
                "live_event": line["live"],
                "over_under": {"appearance_stat": {"appearance_id": appearance, "stat": line["stat"]}},
            }
        )
    sections = {
        "players": list(players.values()),
        "appearances": list(appearances.values()),
        "games": list(games),
        "over_under_lines": rows,
    }
    if keyed:
        sections = {name: {str(row["id"]): row for row in found} for name, found in sections.items()}
    return {**sections, "content_type": kind} if kind else sections


def body(page):
    return json.dumps(page).encode()


def held(underdog, game=212279):
    return {name: pair[0] for name, pair in underdog.lines.get(str(game), {}).items()}


def books_of(points):
    """What The Odds API returns for one game: each book's number of Ann Archer's points."""
    return {
        "bookmakers": [
            {
                "key": book,
                "markets": [
                    {
                        "key": "player_points",
                        "outcomes": [
                            {"name": side, "description": "Ann Archer", "point": point, "price": -110}
                            for side in ("Over", "Under")
                        ],
                    }
                ],
            }
            for book, point in points.items()
        ]
    }


class Books:
    """The Odds API, made up: it lists its games and gives one reading of the books for each look."""

    def __init__(self, *readings, events=None):
        self.readings = list(readings)
        self.events = events or [
            {
                "id": "e1",
                "home_team": "Cleveland Cavaliers",
                "away_team": "Utah Jazz",
                "commence_time": "2026-12-20T23:10:00Z",
            }
        ]
        self.asked = []

    def __call__(self, request):
        self.asked.append(request.url.path)
        headers = {"x-requests-last": "0", "x-requests-remaining": "900"}
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json=self.events, headers=headers)
        return httpx.Response(200, json=self.readings.pop(0), headers={**headers, "x-requests-last": "5"})


class Clock:
    """The scanner's clock for waiting. It only moves when the scanner waits: then the add-on has a turn."""

    def __init__(self):
        self.now, self.addon = 0.0, None

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.addon:
            self.addon()


class Addon:
    """The add-on, made up: each second a look waits, it asks what is wanted and brings the pages for it."""

    def __init__(self, scanner, *, version=None, reload_brings=(), game_page=None):
        self.scanner, self.version = scanner, version or halftime.ADDON
        self.reload_brings, self.game_page = list(reload_brings), game_page
        self.told = []

    def __call__(self):
        want = self.scanner.wanted(self.version)
        if not want:
            return
        self.told.append(want)
        if want.get("reload"):
            for page in self.reload_brings:
                self.scanner.page(body(page), "https://api.underdogfantasy.com/v1/lobbies/content/x", "tab")
        if want.get("open") and self.game_page and self.version == halftime.ADDON:
            self.scanner.page(body(self.game_page), "https://api.underdogfantasy.com/v1/lines", want["open"])


@pytest.fixture
def scanner(tmp_path, monkeypatch):
    monkeypatch.setattr(halftime, "DATA", tmp_path)
    clock = Clock()
    monkeypatch.setattr(halftime, "time", clock)
    made = halftime.Scanner(Namespace(every=180, markets="", books="", max_credits=150, once=True), "the-key")
    made.clock, made.said = clock, []
    made.say = made.said.append
    made.client = httpx.Client(
        transport=httpx.MockTransport(lambda request: pytest.fail("the books were read"))
    )
    return made


def looks(folder):
    return [
        json.loads(line) for file in folder.glob("looks-*.jsonl") for line in file.read_text().splitlines()
    ]


def test_a_page_is_read_as_lists_or_as_dictionaries_by_id():
    lines = [prop("Ann Archer", "24.5"), prop("Bo Burns", "9.5", stat="rebounds")]
    as_lists, by_id = halftime.Underdog(), halftime.Underdog()

    assert as_lists.take(underdog_page(lines), T0) == 2
    assert by_id.take(underdog_page(lines, keyed=True, kind="lines"), T0) == 2

    assert (
        held(by_id) == held(as_lists) == {"annarcher|player_points": "24.5", "boburns|player_rebounds": "9.5"}
    )
    assert by_id.copied == as_lists.copied == {"212279": T0}


def test_a_sport_page_of_team_lines_names_its_games_and_holds_no_props():
    underdog = halftime.Underdog()
    page = underdog_page(
        [team_line(212279), team_line(212281)], games=(JAZZ, HAWKS), keyed=True, kind="match_grouped_lines"
    )

    assert underdog.take(page, T0) == 0

    assert underdog.lines == {} and underdog.copied == {}
    assert underdog.match(ESPN_JAZZ) == "212279"


def test_each_game_has_its_own_time_of_copying():
    underdog = halftime.Underdog()
    both = [prop("Ann Archer", "24.5"), prop("Cy Cole", "7.5", game=212281)]
    underdog.take(underdog_page(both, games=(JAZZ, HAWKS)), T0)

    later = T0 + timedelta(minutes=10)
    underdog.take(underdog_page([prop("Ann Archer", "24.5")], keyed=True, kind="lines"), later)

    assert underdog.copied == {"212279": later, "212281": T0}
    assert held(underdog, 212281) == {"cycole|player_points": "7.5"}


def test_the_newest_page_of_a_game_replaces_its_props_and_those_of_no_other_game():
    underdog = halftime.Underdog()
    first = [
        prop("Ann Archer", "24.5"),
        prop("Bo Burns", "9.5", stat="rebounds"),
        prop("Dee Dunn", "4.5", stat="assists"),
        prop("Cy Cole", "7.5", game=212281),
    ]
    underdog.take(underdog_page(first, games=(JAZZ, HAWKS)), T0)

    game_page = [prop("Ann Archer", "24.5"), prop("Dee Dunn", "4.5", stat="assists", status="suspended")]
    underdog.take(underdog_page(game_page, keyed=True, kind="lines"), T0 + timedelta(seconds=20))

    assert underdog.lines["212279"] == {"annarcher|player_points": ["24.5", "2026-12-21T01:06:14Z"]}
    assert held(underdog, 212281) == {"cycole|player_points": "7.5"}


def test_an_empty_page_marks_no_game_as_copied():
    underdog = halftime.Underdog()
    empty = {"players": {}, "appearances": {}, "games": {}, "over_under_lines": {}}

    assert underdog.take(empty, T0) == 0

    assert underdog.copied == {}


def test_the_same_two_teams_on_two_dates_are_two_games():
    underdog = halftime.Underdog()
    underdog.take(underdog_page([], games=(HEAT_MONDAY, HEAT_WEDNESDAY), keyed=True), T0)
    espn = {"sport": "basketball_nba", "game": "bulls|heat"}

    assert underdog.match({**espn, "day": "2026-12-21"}) == "212289"
    assert underdog.match({**espn, "day": "2026-12-23"}) == "212302"
    assert underdog.match({**espn, "day": "2026-12-22"}) is None
    assert underdog.match({**espn, "sport": "americanfootball_nfl", "day": "2026-12-21"}) is None


def test_every_page_is_saved_with_its_address_and_none_is_written_over(scanner, tmp_path):
    page = body(underdog_page([prop("Ann Archer", "24.5")], keyed=True, kind="lines"))
    address = "https://api.underdogfantasy.com/v1/lines?match_id=212279&match_type=Game"
    tab = "https://app.underdogsports.com" + JAZZ_PAGE

    scanner.page(page, address, tab)
    scanner.page(page, address, tab)
    scanner.page(b"[1, 2]", "https://api.underdogfantasy.com/v1/odd", tab)
    scanner.page(b"<html>", "https://api.underdogfantasy.com/v1/odder", tab)

    notes = [json.loads(line) for line in next(tmp_path.glob("pages-*.jsonl")).read_text().splitlines()]
    assert len({note["file"] for note in notes}) == 4
    assert all((tmp_path / note["file"]).exists() for note in notes)
    assert [(note["read"], note["file"].startswith("underdog-unread-")) for note in notes] == [
        (True, False),
        (True, False),
        (False, True),
        (False, True),
    ]
    assert notes[0] | {"at": "", "file": ""} == {
        "at": "",
        "file": "",
        "address": address,
        "tab": tab,
        "type": "lines",
        "read": True,
        "why_not": "",
        "lines": 1,
        "live": 1,
    }
    assert notes[2]["why_not"].startswith("AttributeError") and notes[3]["why_not"].startswith(
        "JSONDecodeError"
    )
    assert sum("could not be read" in said for said in scanner.said) == 2


def test_with_no_fresh_copy_the_books_are_not_read(scanner, tmp_path):
    scanner.underdog.take(
        underdog_page([prop("Ann Archer", "24.5")]), datetime.now(UTC) - timedelta(minutes=5)
    )

    said = scanner.look(ESPN_JAZZ)

    assert "no fresh Underdog copy of this game, so the books were not read" in said
    assert "The add-on has never asked the scanner anything" in said
    assert scanner.credits == 0 and scanner.looks == {} and "cavaliers|jazz" in scanner.tried
    (look,) = looks(tmp_path)
    assert (look["underdog_fresh"], look["books_read"], look["underdog"], look["books"]) == (
        False,
        False,
        {},
        {},
    )


def test_a_look_has_the_addon_show_the_game_page_and_lists_the_lag_play(scanner, tmp_path):
    sport_page = underdog_page(
        [team_line(212279), team_line(212281)], games=(JAZZ, HAWKS), keyed=True, kind="match_grouped_lines"
    )
    game_page = underdog_page([prop("Ann Archer", "24.5")], keyed=True, kind="lines")
    addon = scanner.clock.addon = Addon(scanner, reload_brings=[sport_page], game_page=game_page)
    books = Books(books_of({"betmgm": 25.5, "bovada": 24.5}), books_of({"betmgm": 26.5, "bovada": 24.5}))
    scanner.client = httpx.Client(transport=httpx.MockTransport(books))

    first = scanner.look(ESPN_JAZZ)
    second = scanner.look(ESPN_JAZZ)

    # The first look learns the game from a reload of the open page, then every look asks for the game page.
    assert addon.told == [{"reload": True}] + [{"open": JAZZ_PAGE, "match_id": "212279"}] * 2
    assert "1 props at the books, 1 on Underdog, 1 on both. First look of this game saved." in first
    assert "LAG PLAYS: 1." in second
    assert "Ann Archer points: OVER 24.5 on Underdog." in second and "BetMGM 25.5 to 26.5" in second
    assert scanner.credits == 10
    assert [(look["underdog_game"], look["books_read"], look["underdog"]) for look in looks(tmp_path)] == [
        ("212279", True, {"annarcher|player_points": "24.5"})
    ] * 2


def test_the_books_game_is_the_one_on_the_same_new_york_date(scanner):
    game_page = underdog_page([prop("Ann Archer", "24.5")], games=(HEAT_MONDAY,), keyed=True, kind="lines")
    game_page["appearances"]["a-Ann Archer-212279"]["match_id"] = 212289
    scanner.clock.addon = Addon(scanner, reload_brings=[game_page], game_page=game_page)
    teams = {"home_team": "Miami Heat", "away_team": "Chicago Bulls"}
    books = Books(
        books_of({"betmgm": 25.5}),
        events=[
            {"id": "wednesday", **teams, "commence_time": "2026-12-24T00:40:00Z"},
            {"id": "monday", **teams, "commence_time": "2026-12-22T00:40:00Z"},
        ],
    )
    scanner.client = httpx.Client(transport=httpx.MockTransport(books))

    scanner.look(
        {**ESPN_JAZZ, "name": "Chicago Bulls at Miami Heat", "game": "bulls|heat", "day": "2026-12-21"}
    )

    assert books.asked[-1].endswith("/events/monday/odds")


def test_an_addon_loaded_before_the_change_is_named_as_the_reason(scanner):
    scanner.underdog.take(underdog_page([], keyed=True), T0)
    scanner.clock.addon = Addon(scanner, version="1.0")

    said = scanner.look(ESPN_JAZZ)

    assert "so the books were not read" in said
    assert "is not this program's add-on (it says 1.0" in said and "chrome://extensions" in said


def test_a_game_no_page_has_named_is_said_so(scanner):
    scanner.clock.addon = Addon(scanner)

    said = scanner.look(ESPN_JAZZ)

    assert "Underdog has not named this game on any page it copied. Open Underdog's NBA page" in said


def test_the_addon_talks_to_the_scanner_over_http(scanner, tmp_path):
    server = halftime.serve(scanner, 0)
    home = f"http://127.0.0.1:{server.server_address[1]}"
    scanner.want = {"open": JAZZ_PAGE, "match_id": "212279"}
    page = urllib.request.Request(
        home + "/underdog",
        data=body(underdog_page([prop("Ann Archer", "24.5")], keyed=True, kind="lines")),
        headers={"X-Page": "https://api.underdogfantasy.com/v1/lines?match_id=212279", "X-Tab": "the tab"},
    )
    try:
        with urllib.request.urlopen(home + "/wanted?v=1.1") as answer:
            first = json.load(answer)
        with urllib.request.urlopen(home + "/wanted?v=1.1") as answer:
            second = json.load(answer)
        with urllib.request.urlopen(page) as answer:
            assert answer.status == 200
        with urllib.request.urlopen(home + "/status") as answer:
            status = json.load(answer)
    finally:
        server.shutdown()

    assert (first, second) == ({"open": JAZZ_PAGE, "match_id": "212279"}, {})
    assert status["addon_version"] == "1.1" and status["underdog_live_props"] == 1
    (note,) = [json.loads(line) for line in next(tmp_path.glob("pages-*.jsonl")).read_text().splitlines()]
    assert (note["address"], note["tab"]) == (
        "https://api.underdogfantasy.com/v1/lines?match_id=212279",
        "the tab",
    )


ADDON_RUN = """
const calls = [];
let listener;
const [tabs, want, asker] = process.argv.slice(2, 5).map((text) => JSON.parse(text));
globalThis.chrome = {
  runtime: {
    onMessage: { addListener: (made) => (listener = made) },
    getManifest: () => ({ version: "1.1" }),
  },
  tabs: {
    query: async () => tabs,
    reload: async (id) => calls.push(["reload", id]),
    update: async (id, change) => calls.push(["open", id, change.url]),
  },
};
globalThis.fetch = async (url, sent) => {
  const from = (sent && sent.headers) || {};
  if (sent && sent.method === "POST") calls.push(["post", url, from["X-Page"], from["X-Tab"]]);
  else calls.push(["asked", url]);
  return { json: async () => want };
};
require("vm").runInThisContext(require("fs").readFileSync(process.argv[1], "utf8"));
listener({ kind: process.argv[5], url: "the address", body: "{}" }, { tab: asker });
setTimeout(() => console.log(JSON.stringify(calls)), 50);
"""
SITE = "https://app.underdogsports.com"
FEATURED = {"id": 5, "url": SITE + "/pick-em/search/all/featured"}
ON_JAZZ = {"id": 9, "url": SITE + JAZZ_PAGE}
ON_HAWKS = {"id": 7, "url": SITE + "/pick-em/higher-lower/all/NBA?match_id=212281&match_type=Game"}
OPEN_JAZZ = {"open": JAZZ_PAGE, "match_id": "212279"}


def addon_does(tabs, want, asker, kind="wanted"):
    """What the add-on's background script does, run by node with a made-up Chrome."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = str(HALFTIME / "extension" / "background.js")
    ran = subprocess.run(
        [node, "-e", ADDON_RUN, script, json.dumps(tabs), json.dumps(want), json.dumps(asker), kind],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(ran.stdout)


def test_the_addon_keeps_to_the_tab_that_shows_a_game():
    home = "http://127.0.0.1:8765"
    asked = ["asked", home + "/wanted?v=1.1"]
    did = ["post", home + "/did", None, None]

    # A tab already on that game is reloaded, whichever tab asked.
    assert addon_does([FEATURED, ON_JAZZ, ON_HAWKS], OPEN_JAZZ, FEATURED) == [asked, ["reload", 9], did]
    # No tab on that game: a tab on another game's page is pointed at it, and Featured is left alone.
    assert addon_does([FEATURED, ON_HAWKS], OPEN_JAZZ, FEATURED) == [
        asked,
        ["open", 7, SITE + JAZZ_PAGE],
        did,
    ]
    # No tab on any game: the tab that asked is pointed at it.
    assert addon_does([FEATURED], OPEN_JAZZ, FEATURED) == [asked, ["open", 5, SITE + JAZZ_PAGE], did]
    # A plain reload is of the tab that asked, and with nothing wanted nothing is done.
    assert addon_does([FEATURED, ON_HAWKS], {"reload": True}, FEATURED) == [asked, ["reload", 5], did]
    assert addon_does([FEATURED, ON_HAWKS], {}, FEATURED) == [asked]


def test_the_addon_passes_a_page_on_with_its_address_and_its_tab():
    passed = addon_does([FEATURED], {}, ON_JAZZ, kind="lines")

    assert passed == [["post", "http://127.0.0.1:8765/underdog", "the address", SITE + JAZZ_PAGE]]
