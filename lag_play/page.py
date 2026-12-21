"""Build the page the founder reads on his phone: the watch's latest book reads, its lag plays, the grades.

Run: .venv/bin/python lag_play/page.py OUT_DIR [YYYYMMDD]. It reads only the files the watch and the grader
already save (watch-<sport>.json, plays-<day>.jsonl, graded.json); it reads no odds and spends no credits.
"""

from __future__ import annotations

import html
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

DATA = Path(__file__).resolve().parent / "data"
ET = ZoneInfo("America/New_York")
BOOKS = [("betrivers", "BetRivers"), ("betmgm", "BetMGM"), ("bovada", "Bovada"), ("hardrockbet", "Hard Rock")]
NAME = dict(BOOKS)
STAT = {
    "player_points": "points",
    "player_rebounds": "rebounds",
    "player_assists": "assists",
    "player_points_rebounds_assists": "pts + reb + ast",
    "player_threes": "threes",
    "player_pass_yds": "passing yards",
    "player_rush_yds": "rushing yards",
    "player_reception_yds": "receiving yards",
    "player_receptions": "receptions",
    "player_pass_completions": "completions",
}
SPORT = {"basketball_nba": "NBA", "americanfootball_nfl": "NFL"}


def when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def clock(text: str) -> str:
    return when(text).astimezone(ET).strftime("%-I:%M %p")


def num(value: str | None) -> str:
    return "" if value is None else f"{Decimal(value).normalize():f}"


def esc(value: object) -> str:
    return html.escape(str(value))


def plays_rows(day: str) -> list[dict]:
    path = DATA / f"plays-{day}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def plays_html(rows: list[dict], grades: dict[tuple[str, str, str, str], dict]) -> str:
    out = []
    for play in sorted(rows, key=lambda p: p["at"], reverse=True):
        moved = "; ".join(f"{NAME.get(b, b)} {num(was)} to {num(to)}" for b, was, to in play["moved"])
        others = "; ".join(f"{NAME.get(b, b)} {num(to)}" for b, to in play["others"]) or "none"
        pay = play.get(f"{play['side']}_pays")
        if pay is None:
            pay_text, pay_class = "not saved", "muted"
        else:
            pay_text, pay_class = f"{num(pay)}x", "warn" if Decimal(pay) < 1 else "ok"
        grade = grades.get((play["game"], play["prop"], play["side"], play["line"]), {})
        result = grade.get("result", "")
        if result in ("won", "lost"):
            badge = f'<span class="pill {result}">{result.upper()} with {esc(grade["final"])}</span>'
        else:
            badge = '<span class="pill open">not finished</span>'
        same = ", ".join(NAME.get(b, b) for b in play.get("same", []))
        out.append(
            f'<article class="play"><header><h3>{esc(play["player"])} '
            f"{esc(STAT.get(play['market'], play['market']))} "
            f"<b>{play['side'].upper()} {num(play['line'])}</b></h3>{badge}</header>"
            f'<p class="meta">{esc(play["game"])} · found {clock(play["at"])} ET · '
            f"starts {clock(play['starts'])} ET</p>"
            f"<dl><dt>Book that moved</dt><dd>{esc(moved)}</dd>"
            f"<dt>Books already past it</dt><dd>{esc(others)}</dd>"
            + (f"<dt>On Underdog's number</dt><dd>{esc(same)}</dd>" if same else "")
            + f'<dt>Underdog pays on this side</dt><dd class="{pay_class}">{pay_text}</dd></dl></article>'
        )
    return "\n".join(out) or '<p class="muted">No lag plays saved yet.</p>'


def looks_html() -> str:
    """The last read of the books for each game the watch looked at, next to Underdog's number."""
    out = []
    for sport, label in SPORT.items():
        path = DATA / f"watch-{sport}.json"
        if not path.exists():
            continue
        state = json.loads(path.read_text())
        underdog: dict[str, list[str]] = {}
        for props in state.get("underdog", {}).values():
            underdog.update(props)
        for look in sorted(state.get("looks", {}).values(), key=lambda v: v["at"], reverse=True):
            rows = []
            for prop, books in sorted(look["numbers"].items()):
                player, market = prop.split("|")
                mine = underdog.get(prop)
                cells = "".join(
                    f'<td class="{"diff" if mine and b in books and books[b] != mine[0] else ""}">'
                    f"{num(books.get(b))}</td>"
                    for b, _ in BOOKS
                )
                rows.append(
                    f"<tr><th>{esc(player)}</th><td>{esc(STAT.get(market, market))}</td>"
                    f'<td class="ud">{num(mine[0]) if mine else ""}</td>{cells}</tr>'
                )
            head = "".join(f"<th>{name}</th>" for _, name in BOOKS)
            out.append(
                f"<details><summary>{label} game read at {clock(look['at'])} ET · {len(rows)} props</summary>"
                f'<div class="scroll"><table><thead><tr><th>Player</th><th>Stat</th><th>Underdog</th>{head}'
                f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div></details>"
            )
    return "\n".join(out) or '<p class="muted">The watch has not read the books yet.</p>'


def build(day: str) -> str:
    rows = plays_rows(day)
    graded_path = DATA / "graded.json"
    graded = json.loads(graded_path.read_text()) if graded_path.exists() else []
    graded = graded if isinstance(graded, list) else graded.get("picks", [])
    grades = {(g["game"], g["prop"], g["side"], g["line"]): g for g in graded}
    won = sum(1 for g in graded if g.get("result") == "won")
    lost = sum(1 for g in graded if g.get("result") == "lost")
    share = f"{round(100 * won / (won + lost))}%" if won + lost else "none yet"
    picks = len({(p["game"], p["prop"], p["side"], p["line"]) for p in rows})
    now = datetime.now(UTC).astimezone(ET).strftime("%-I:%M %p ET, %b %-d")
    return (
        PAGE.replace("{{NOW}}", now)
        .replace("{{PICKS}}", str(picks))
        .replace("{{WON}}", str(won))
        .replace("{{LOST}}", str(lost))
        .replace("{{SHARE}}", share)
        .replace("{{PLAYS}}", plays_html(rows, grades))
        .replace("{{LOOKS}}", looks_html())
    )


PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lag watch log</title>
<meta name="claude:search" content="A log of a sports line watcher. It lists each lag play found, the sportsbook that moved, the pick'em app's number and payout, the final result once the game ends, and the latest sportsbook numbers read for each game. A phone-sized list of cards with a tally at the top.">
<style>
:root {
  /* One column for a phone: tally, then plays newest first, then the raw book reads. */
  --paper: #f3f4f1; --card: #ffffff; --ink: #17201c; --muted: #5d6963; --rule: #d6dbd6;
  --accent: #0f5c4d; --won: #1b6e3c; --lost: #a3271f; --warn: #8a5a00;
  --body: "IBM Plex Sans", system-ui, -apple-system, "Segoe UI", sans-serif;
  --mono: "IBM Plex Mono", ui-monospace, Menlo, monospace;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --paper: #111614; --card: #1a211e; --ink: #e8ece9; --muted: #9aa69f; --rule: #2d3732;
  --accent: #6fcdb6; --won: #6bd08f; --lost: #f08a80; --warn: #e6b450; color-scheme: dark; } }
:root[data-theme="dark"] {
  --paper: #111614; --card: #1a211e; --ink: #e8ece9; --muted: #9aa69f; --rule: #2d3732;
  --accent: #6fcdb6; --won: #6bd08f; --lost: #f08a80; --warn: #e6b450; color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 16px/1.45 var(--body); }
main { max-width: 720px; margin: 0 auto; padding: 20px 16px 48px; display: grid; gap: 20px; }
h1 { font-size: 1.5rem; margin: 0; text-wrap: balance; }
h2 { font-size: 1.05rem; margin: 0 0 10px; color: var(--accent); }
h3 { font-size: 1rem; margin: 0; font-weight: 500; }
.muted, .meta { color: var(--muted); }
.meta { font-size: .85rem; margin: 4px 0 10px; }
.tally { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
.tally div { background: var(--card); border: 1px solid var(--rule); border-radius: 8px; padding: 10px; }
.tally b { display: block; font: 600 1.35rem var(--mono); font-variant-numeric: tabular-nums; }
.tally span { font-size: .78rem; color: var(--muted); }
.plays { display: grid; gap: 10px; }
.play { background: var(--card); border: 1px solid var(--rule); border-radius: 8px; padding: 12px 14px; }
.play header { display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; align-items: baseline; }
dl { display: grid; grid-template-columns: auto 1fr; gap: 4px 12px; margin: 0; font-size: .9rem; }
dt { color: var(--muted); } dd { margin: 0; font-family: var(--mono); font-size: .85rem; }
.pill { font: 600 .72rem var(--mono); padding: 2px 8px; border-radius: 999px; border: 1px solid currentColor; }
.won, .ok { color: var(--won); } .lost { color: var(--lost); } .warn { color: var(--warn); } .open { color: var(--muted); }
details { background: var(--card); border: 1px solid var(--rule); border-radius: 8px; padding: 10px 14px; margin-bottom: 8px; }
summary { cursor: pointer; font-weight: 500; }
summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.scroll { overflow-x: auto; margin-top: 10px; }
table { border-collapse: collapse; font: .8rem var(--mono); font-variant-numeric: tabular-nums; width: 100%; }
th, td { padding: 4px 8px; border-bottom: 1px solid var(--rule); text-align: right; white-space: nowrap; }
tbody th, thead th:first-child, td:nth-child(2), thead th:nth-child(2) { text-align: left; }
.ud { color: var(--accent); font-weight: 600; } .diff { color: var(--warn); font-weight: 600; }
</style>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&family=IBM+Plex+Sans:wght@400;500;600&display=swap">
</head>
<body>
<main>
<header>
<h1>Lag watch log</h1>
<p class="meta">Updated {{NOW}}. Paper record only: nothing here is a bet placed.</p>
</header>
<section class="tally" aria-label="Tally">
<div><b>{{PICKS}}</b><span>picks found</span></div>
<div><b>{{WON}}</b><span>won</span></div>
<div><b>{{LOST}}</b><span>lost</span></div>
<div><b>{{SHARE}}</b><span>won (58% breaks even)</span></div>
</section>
<section>
<h2>Lag plays, newest first</h2>
<div class="plays">
{{PLAYS}}
</div>
</section>
<section>
<h2>Latest book numbers the watch read</h2>
<p class="meta">Tap a game to see every prop. A book number in amber differs from Underdog's. Player names here are the watch's short keys.</p>
{{LOOKS}}
</section>
</main>
</body>
</html>
"""


def run() -> int:
    out = Path(sys.argv[1])
    day = sys.argv[2] if len(sys.argv) > 2 else datetime.now(UTC).astimezone(ET).strftime("%Y%m%d")
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(build(day))
    print(out / "index.html")
    return 0


if __name__ == "__main__":
    sys.exit(run())
