"""The lag watch's log in the database: every read of the books beside the app, and every lag play."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, select, update
from sqlalchemy.dialects.postgresql import insert

from slip_scanner.db.models import LagPlay, LagRead

APP = "underdog"


def _pay(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def save_look(
    connection: Connection,
    *,
    read_at: datetime,
    sport: str,
    home_team: str,
    away_team: str,
    starts_at: datetime,
    book_lines: dict[str, dict[str, str]],
    app_lines: dict[str, str],
    app_pays: dict[str, list[str | None]],
) -> int:
    """Save one look at one game: each prop a book or the app has up. Returns how many props were saved.

    `book_lines` is prop -> book -> number, `app_lines` is prop -> the app's number, `app_pays` is
    prop -> [over, under], where a prop is `player_key|stat`.
    """
    rows = []
    for prop in sorted(set(book_lines) | set(app_lines)):
        player_key, stat = prop.split("|")
        over, under = app_pays.get(prop, [None, None])
        rows.append(
            {
                "read_at": read_at,
                "sport": sport,
                "home_team": home_team,
                "away_team": away_team,
                "starts_at": starts_at,
                "player_key": player_key,
                "stat": stat,
                "app": APP,
                "app_line": _pay(app_lines.get(prop)),
                "app_over_pays": _pay(over),
                "app_under_pays": _pay(under),
                "book_lines": book_lines.get(prop, {}),
            }
        )
    if rows:
        connection.execute(insert(LagRead).on_conflict_do_nothing(constraint="uq_lag_read_look_prop"), rows)
    return len(rows)


def save_play(connection: Connection, play: dict[str, Any], *, home_team: str, away_team: str) -> None:
    """Save one lag play as the watch writes it to its file. A play already saved is left as it is."""
    player_key, stat = play["prop"].split("|")
    connection.execute(
        insert(LagPlay)
        .values(
            found_at=datetime.fromisoformat(play["at"].replace("Z", "+00:00")),
            sport=play["sport"],
            home_team=home_team,
            away_team=away_team,
            starts_at=datetime.fromisoformat(play["starts"].replace("Z", "+00:00")),
            player=play["player"],
            player_key=player_key,
            stat=stat,
            app=APP,
            side=play["side"],
            app_line=Decimal(play["line"]),
            app_over_pays=_pay(play.get("over_pays")),
            app_under_pays=_pay(play.get("under_pays")),
            moved=play["moved"],
            others=play["others"],
            same=play.get("same"),
            origin="rebuilt" if play.get("source") else "watch",
        )
        .on_conflict_do_nothing(constraint="uq_lag_play_look_pick")
    )


def plays_between(connection: Connection, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """The lag plays of games that start in [start, end), in the shape the watch writes to its file."""
    rows = connection.execute(
        select(LagPlay).where(LagPlay.starts_at >= start, LagPlay.starts_at < end).order_by(LagPlay.found_at)
    ).all()
    return [
        {
            "at": row.found_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sport": row.sport,
            "game": f"{row.away_team} at {row.home_team}",
            "starts": row.starts_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "player": row.player,
            "market": row.stat,
            "prop": f"{row.player_key}|{row.stat}",
            "side": row.side,
            "line": f"{row.app_line.normalize():f}",
            "moved": row.moved,
            "others": row.others,
            "same": row.same,
            "over_pays": None if row.app_over_pays is None else f"{row.app_over_pays.normalize():f}",
            "under_pays": None if row.app_under_pays is None else f"{row.app_under_pays.normalize():f}",
        }
        for row in rows
    ]


def save_grade(
    connection: Connection, pick: dict[str, Any], *, result: str, actual_value: int | None, at: datetime
) -> int:
    """Write a pick's result on every look that listed it. Returns how many rows it marked."""
    away_team, home_team = pick["game"].split(" at ")
    player_key, stat = pick["prop"].split("|")
    done = connection.execute(
        update(LagPlay)
        .where(
            LagPlay.sport == pick["sport"],
            LagPlay.home_team == home_team,
            LagPlay.away_team == away_team,
            LagPlay.starts_at == datetime.fromisoformat(pick["starts"].replace("Z", "+00:00")),
            LagPlay.player_key == player_key,
            LagPlay.stat == stat,
            LagPlay.side == pick["side"],
            LagPlay.app_line == Decimal(pick["line"]),
        )
        .values(result=result, actual_value=actual_value, graded_at=at)
    )
    return done.rowcount
