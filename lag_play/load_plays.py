"""Copy the lag plays in the watch's files into the database. Safe to run again: a play is saved once.

.venv/bin/python lag_play/load_plays.py
"""

import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, select

from slip_scanner import lag_log
from slip_scanner.config import load_settings
from slip_scanner.db.models import LagPlay

DATA = Path(__file__).resolve().parent / "data"


def run() -> int:
    engine = create_engine(load_settings().database_url, pool_pre_ping=True)
    read = 0
    with engine.begin() as connection:
        for path in sorted(DATA.glob("plays-*.jsonl")):
            for line in path.read_text().splitlines():
                play = json.loads(line)
                away, home = play["game"].split(" at ")
                lag_log.save_play(connection, play, home_team=home, away_team=away)
                read += 1
        held = connection.execute(select(func.count()).select_from(LagPlay)).scalar_one()
    print(f"Plays in the files: {read}. Plays in the database now: {held}.")
    return 0


if __name__ == "__main__":
    sys.exit(run())
