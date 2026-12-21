from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select

from slip_scanner import lag_log
from slip_scanner.db.models import LagPlay, LagRead

AT = datetime(2026, 12, 21, 0, 56, 13, tzinfo=UTC)
STARTS = datetime(2026, 12, 21, 1, 10, tzinfo=UTC)
PLAY = {
    "at": "2026-12-21T00:56:13Z",
    "sport": "basketball_nba",
    "game": "Detroit Pistons at Boston Celtics",
    "starts": "2026-12-21T01:10:00Z",
    "player": "Daniss Jenkins",
    "market": "player_threes",
    "prop": "danissjenkins|player_threes",
    "side": "under",
    "line": "2.5",
    "moved": [["betmgm", "2.5", "1.5"]],
    "others": [["hardrockbet", "1.5"]],
    "same": ["bovada"],
    "over_pays": "1.18",
    "under_pays": "0.75",
}


def test_a_look_saves_each_prop_with_the_books_and_the_app(clean_engine):
    with clean_engine.begin() as connection:
        saved = lag_log.save_look(
            connection,
            read_at=AT,
            sport="basketball_nba",
            home_team="Boston Celtics",
            away_team="Detroit Pistons",
            starts_at=STARTS,
            book_lines={"danissjenkins|player_threes": {"betmgm": "1.5", "bovada": "2.5"}},
            app_lines={"danissjenkins|player_threes": "2.5", "jaysontatum|player_points": "26.5"},
            app_pays={"danissjenkins|player_threes": ["1.18", "0.75"]},
        )
        rows = {row.player_key: row for row in connection.execute(select(LagRead)).all()}
    assert saved == 2
    assert rows["danissjenkins"].book_lines == {"betmgm": "1.5", "bovada": "2.5"}
    assert rows["danissjenkins"].app_line == Decimal("2.5")
    assert rows["danissjenkins"].app_under_pays == Decimal("0.75")
    assert rows["jaysontatum"].book_lines == {}
    assert rows["jaysontatum"].app_over_pays is None


def test_a_play_is_saved_once_read_back_as_written_and_graded(clean_engine):
    with clean_engine.begin() as connection:
        for _ in range(2):
            lag_log.save_play(connection, PLAY, home_team="Boston Celtics", away_team="Detroit Pistons")
        later = PLAY | {"at": "2026-12-21T01:01:13Z", "over_pays": None, "under_pays": None, "same": None}
        lag_log.save_play(connection, later, home_team="Boston Celtics", away_team="Detroit Pistons")
        read = lag_log.plays_between(
            connection, datetime(2026, 12, 20, 5, tzinfo=UTC), datetime(2026, 12, 21, 5, tzinfo=UTC)
        )
        marked = lag_log.save_grade(connection, read[0], result="won", actual_value=1, at=AT)
        rows = connection.execute(select(LagPlay).order_by(LagPlay.found_at)).all()
    assert len(rows) == 2
    assert read[0] == PLAY
    assert read[1]["under_pays"] is None
    assert marked == 2
    assert [(row.result, row.actual_value, row.origin) for row in rows] == [("won", 1, "watch")] * 2
