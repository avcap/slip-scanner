"""Grade the lag plays the watch saved, against ESPN's final box scores. Free: it spends no credits.

Each distinct pick (player, stat type, side, Underdog's number) is graded once, however many looks listed
it, with the most books it ever had past Underdog's number. A pick whose player did not play is left out.

  .venv/bin/python lag_play/grade.py            every saved day
  .venv/bin/python lag_play/grade.py 20261220   one day
"""

import json
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, create_engine

from slip_scanner import lag_log
from slip_scanner.comparison.text import STAT_NAMES
from slip_scanner.config import load_settings
from slip_scanner.matching import player_key, team_key
from slip_scanner.practice.espn import Espn, GameState

DATA = Path(__file__).resolve().parent / "data"
ET = ZoneInfo("America/New_York")


def saved_plays(engine: Engine, days: list[str]) -> list[dict]:
    """The lag plays in the database, for games that start on the given Eastern days, or all of them."""
    with engine.connect() as connection:
        if not days:
            return lag_log.plays_between(
                connection, datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)
            )
        plays: list[dict] = []
        for day in days:
            start = datetime.strptime(day, "%Y%m%d").replace(tzinfo=ET)
            plays += lag_log.plays_between(connection, start, start + timedelta(days=1))
        return plays


def picks(plays: list[dict]) -> list[dict]:
    """The distinct picks of the saved plays, each with the most books it had past Underdog's number."""
    best: dict[tuple[str, str, str, str], dict] = {}
    for play in plays:
        play["books"] = len(play["moved"]) + len(play["others"])
        key = (play["game"], play["prop"], play["side"], play["line"])
        if key not in best or play["books"] > best[key]["books"]:
            best[key] = {**play, "first_at": best.get(key, play)["at"]}
    return list(best.values())


def grade(found: list[dict]) -> list[dict]:
    boxes: dict[tuple[str, str], tuple[GameState, dict[str, dict[str, int]]] | None] = {}
    for pick in found:
        starts = datetime.fromisoformat(pick["starts"].replace("Z", "+00:00")).astimezone(ET)
        away, home = pick["game"].split(" at ")
        where = (pick["sport"], pick["game"])
        if where not in boxes:
            with Espn(pick["sport"]) as espn:
                teams = {team_key(home), team_key(away)}
                game = next(
                    (
                        g
                        for g in espn.games(starts.date())
                        if {team_key(g.home_team), team_key(g.away_team)} == teams
                    ),
                    None,
                )
                if game is None:
                    boxes[where] = None
                elif game.state is not GameState.FINAL:
                    boxes[where] = (game.state, {})
                else:
                    players = {player_key(p.name): dict(p.stats) for p in espn.players(game) if p.played}
                    boxes[where] = (game.state, players)
        box = boxes[where]
        if box is None:
            pick["result"] = "game not found on ESPN"
        elif box[0] is not GameState.FINAL:
            pick["result"] = "game not finished"
        else:
            stats = box[1].get(pick["prop"].split("|")[0])
            if stats is None or pick["market"] not in stats:
                pick["result"] = "did not play"
            else:
                pick["final"] = stats[pick["market"]]
                over = Decimal(pick["final"]) > Decimal(pick["line"])
                pick["result"] = "won" if over == (pick["side"] == "over") else "lost"
    return found


def lag_pay(row: dict) -> Decimal | None:
    """Underdog's payout on the side of the pick, when the watch saved it."""
    pay = row.get(f"{row['side']}_pays")
    return None if pay is None else Decimal(pay)


def record(rows: list[dict]) -> str:
    count = Counter(row["result"] for row in rows)
    done = count["won"] + count["lost"]
    share = f", {round(100 * count['won'] / done)}% won" if done else ""
    return f"{count['won']} won, {count['lost']} lost{share}"


def run() -> int:
    engine = create_engine(load_settings().database_url, pool_pre_ping=True)
    rows = grade(picks(saved_plays(engine, sys.argv[1:])))
    if not rows:
        print("No saved lag plays.")
        return 0
    for row in sorted(rows, key=lambda r: (r["starts"], r["game"], r["player"])):
        final = f"finished with {row['final']}" if "final" in row else row["result"]
        mark = row["result"].upper() if "final" in row else "-"
        print(
            f"{mark:5} {row['player']} {STAT_NAMES.get(row['market'], row['market'])} {row['side'].upper()} "
            f"{row['line']} ({row['game']}): {final}. Books past Underdog: {row['books']}."
            + (f" Underdog pays {lag_pay(row)}x." if lag_pay(row) is not None else "")
        )
    graded = [row for row in rows if "final" in row]
    waiting = Counter(row["result"] for row in rows if "final" not in row)
    print(f"\nLAG PLAYS GRADED: {len(graded)}. {record(graded)}.")
    for label, test in (
        ("1 book", lambda n: n == 1),
        ("2 books", lambda n: n == 2),
        ("3 or more books", lambda n: n >= 3),
    ):
        some = [row for row in graded if test(row["books"])]
        if some:
            print(f"  With {label} past Underdog: {record(some)}.")
    # Founder, 2026-12-20: a play where Underdog pays less than 1x on the lag side is kept apart.
    for label, rows_of in (
        ("Underdog paid the full 1x or more on the lag side", lambda pay: pay is not None and pay >= 1),
        ("Underdog paid less than 1x on the lag side", lambda pay: pay is not None and pay < 1),
        ("Underdog's payout was not saved", lambda pay: pay is None),
    ):
        some = [row for row in graded if rows_of(lag_pay(row))]
        if some:
            print(f"  {label}: {record(some)}.")
    for why, number in waiting.items():
        print(f"  Not graded, {why}: {number}.")
    print("Break-even is about 58% for a two-pick slip paying 3x; lower payouts need more.")
    words = {
        "won": "won",
        "lost": "lost",
        "did not play": "did_not_play",
        "game not found on ESPN": "not_found",
    }
    now = datetime.now(UTC)
    with engine.begin() as connection:
        marked = sum(
            lag_log.save_grade(
                connection, row, result=words[row["result"]], actual_value=row.get("final"), at=now
            )
            for row in rows
            if row["result"] in words
        )
    print(f"Results written to the database on {marked} saved plays.")
    DATA.mkdir(exist_ok=True)
    (DATA / "graded.json").write_text(json.dumps(rows, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(run())
