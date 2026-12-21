"""Build the founder's phone page from the live database: the lag plays, their results, the latest book reads.

Run: .venv/bin/python lag_play/page.py OUT_DIR [YYYYMMDD]. It reads only Neon's lag_play and lag_read tables;
it reads no odds and spends no credits.
"""

from __future__ import annotations

import html
import sys
from datetime import UTC, datetime, timedelta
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


def num(value: str | None) -> str:
    return "" if value is None else f"{Decimal(value).normalize():f}"


def esc(value: object) -> str:
    return html.escape(str(value))


def from_neon(day: str) -> tuple[list[dict], list[dict]]:
    """The day's lag plays and the latest read of each game, from the live database."""
    from sqlalchemy import create_engine, text

    from slip_scanner.config import load_settings

    start = datetime.strptime(day, "%Y%m%d").replace(tzinfo=ET)
    end = start + timedelta(days=1)
    engine = create_engine(load_settings().database_url, pool_pre_ping=True)
    with engine.connect() as connection:
        plays = [
            dict(row._mapping)
            for row in connection.execute(
                text(
                    "SELECT found_at, sport, home_team, away_team, starts_at, player, stat, side, app_line,"
                    " app_over_pays, app_under_pays, moved, others, same, result, actual_value FROM lag_play"
                    " WHERE starts_at >= :start AND starts_at < :end ORDER BY found_at DESC"
                ),
                {"start": start, "end": end},
            )
        ]
        reads = [
            dict(row._mapping)
            for row in connection.execute(
                text(
                    "SELECT r.* FROM lag_read r JOIN (SELECT sport, home_team, max(read_at) AS read_at"
                    " FROM lag_read WHERE starts_at >= :start AND starts_at < :end GROUP BY 1, 2) last"
                    " USING (sport, home_team, read_at) ORDER BY read_at DESC, player_key, stat"
                ),
                {"start": start, "end": end},
            )
        ]
    engine.dispose()
    return plays, reads


def text_of(value: Decimal | str | None) -> str:
    return "" if value is None else f"{Decimal(value).normalize():f}"


def stamp(moment: datetime) -> str:
    return moment.astimezone(ET).strftime("%-I:%M %p")


def plays_html(plays: list[dict]) -> str:
    out = []
    for play in plays:
        moved = "; ".join(f"{NAME.get(b, b)} {num(was)} to {num(to)}" for b, was, to in play["moved"])
        others = "; ".join(f"{NAME.get(b, b)} {num(to)}" for b, to in play["others"]) or "none"
        pay = play[f"app_{play['side']}_pays"]
        if pay is None:
            pay_text, pay_class = "not saved", "muted"
        else:
            pay_text, pay_class = f"{text_of(pay)}x", "warn" if pay < 1 else "ok"
        if play["result"] in ("won", "lost"):
            badge = f'<span class="pill {play["result"]}">{play["result"].upper()} with {play["actual_value"]}</span>'
        elif play["result"] == "pending":
            badge = '<span class="pill open">not finished</span>'
        else:
            badge = f'<span class="pill open">{esc(play["result"].replace("_", " "))}</span>'
        same = ", ".join(NAME.get(b, b) for b in play["same"] or [])
        out.append(
            f'<article class="play"><header><h3>{esc(play["player"])} '
            f"{esc(STAT.get(play['stat'], play['stat']))} "
            f"<b>{play['side'].upper()} {text_of(play['app_line'])}</b></h3>{badge}</header>"
            f'<p class="meta">{esc(play["away_team"])} at {esc(play["home_team"])} · found '
            f"{stamp(play['found_at'])} ET · starts {stamp(play['starts_at'])} ET</p>"
            f"<dl><dt>Book that moved</dt><dd>{esc(moved)}</dd>"
            f"<dt>Books already past it</dt><dd>{esc(others)}</dd>"
            + (f"<dt>On Underdog's number</dt><dd>{esc(same)}</dd>" if same else "")
            + f'<dt>Underdog pays on this side</dt><dd class="{pay_class}">{pay_text}</dd></dl></article>'
        )
    return "\n".join(out) or '<p class="muted">No lag plays saved yet.</p>'


def looks_html(reads: list[dict]) -> str:
    """The last read of the books for each game, next to Underdog's number and payouts."""
    games: dict[tuple[str, str], list[dict]] = {}
    for read in reads:
        games.setdefault((read["sport"], read["home_team"]), []).append(read)
    out = []
    head = "".join(f"<th>{name}</th>" for _, name in BOOKS)
    for rows in games.values():
        first = rows[0]
        lines = []
        for read in rows:
            mine = text_of(read["app_line"])
            cells = "".join(
                f'<td class="{"diff" if mine and b in read["book_lines"] and num(read["book_lines"][b]) != mine else ""}">'
                f"{num(read['book_lines'].get(b))}</td>"
                for b, _ in BOOKS
            )
            pays = f"{text_of(read['app_over_pays'])} / {text_of(read['app_under_pays'])}" if mine else ""
            lines.append(
                f"<tr><th>{esc(read['player_key'])}</th><td>{esc(STAT.get(read['stat'], read['stat']))}</td>"
                f'<td class="ud">{mine}</td><td>{pays}</td>{cells}</tr>'
            )
        out.append(
            f"<details><summary>{esc(first['away_team'])} at {esc(first['home_team'])} · read at "
            f"{stamp(first['read_at'])} ET · {len(lines)} props</summary>"
            f'<div class="scroll"><table><thead><tr><th>Player</th><th>Stat</th><th>Underdog</th>'
            f"<th>Pays over / under</th>{head}</tr></thead><tbody>{''.join(lines)}</tbody></table></div></details>"
        )
    return "\n".join(out) or '<p class="muted">No book reads saved in the database yet today.</p>'


def build(day: str) -> str:
    plays, reads = from_neon(day)
    picks: dict[tuple[object, ...], str] = {}
    for play in plays:
        key = (play["home_team"], play["player"], play["stat"], play["side"], play["app_line"])
        picks[key] = play["result"]
    won = sum(1 for r in picks.values() if r == "won")
    lost = sum(1 for r in picks.values() if r == "lost")
    share = f"{round(100 * won / (won + lost))}%" if won + lost else "none yet"
    now = datetime.now(UTC).astimezone(ET).strftime("%-I:%M %p ET, %b %-d")
    return (
        PAGE.replace("{{NOW}}", now)
        .replace("{{PICKS}}", str(len(picks)))
        .replace("{{WON}}", str(won))
        .replace("{{LOST}}", str(lost))
        .replace("{{SHARE}}", share)
        .replace("{{PLAYS}}", plays_html(plays))
        .replace("{{LOOKS}}", looks_html(reads))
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
<p class="meta">Built from the live database at {{NOW}}. Paper record only: nothing here is a bet placed.</p>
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
<p class="meta">Tap a game to see every prop at its last read. A book number in amber differs from Underdog's.</p>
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
