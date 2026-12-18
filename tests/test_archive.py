"""The nightly move from the live database to the archive, with two real databases."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from slip_scanner import archive
from slip_scanner.archive import ArchiveError, move_old_rows
from slip_scanner.collector import store
from slip_scanner.collector.board import AppLine, pull_boards
from slip_scanner.collector.provider import PropQuote, ScheduledGame
from slip_scanner.db.models import (
    BoardImport,
    BoardLine,
    CollectorRun,
    Game,
    GameRead,
    Player,
    PracticeBet,
    PracticePick,
    PropSnapshot,
    Slip,
    SlipLeg,
    SlipLegQuote,
    StatType,
)

NOW = datetime(2026, 12, 17, 10, tzinfo=UTC)
BEFORE = NOW - timedelta(days=14)
MOVED = (CollectorRun, GameRead, BoardImport, PropSnapshot, BoardLine, PracticeBet)


def play(engine, days_ago, result="won", readings=3):
    """One game: a price that changes on every reading, an app line, and a rating of the last price."""
    tip = NOW - timedelta(days=days_ago)
    game = ScheduledGame(f"game-{days_ago}", "Boston Celtics", "Washington Wizards", tip)

    class App:
        key, sport = "underdog", "basketball_nba"

        def lines(self):
            return [AppLine(game, "Jayson Tatum", "points", Decimal("27.5"), Decimal("1.1"), None)]

    for reading in range(readings):
        read_at = tip - timedelta(minutes=2 * (readings - reading))
        with engine.begin() as connection:
            source = store.source_id(connection, "fanduel")
            run = store.start_run(connection, source, "closing", read_at)
            [price] = store.save_prices(
                connection,
                run=run,
                source=source,
                game=game,
                quotes=[
                    PropQuote(
                        "fanduel", "FanDuel", "player_points", "T", Decimal("27.5"), -110 - reading, 101, None
                    )
                ],
                markets=["player_points"],
                books=["fanduel"],
                read_at=read_at,
            )
        pull_boards(engine, [App()], clock=lambda now=read_at: now)
    graded = result != "pending"
    with engine.begin() as connection:
        connection.execute(
            PracticeBet.__table__.insert().values(
                rated_at=read_at,
                price_snapshot_id=price.snapshot_id,
                price_captured_at=price.snapshot_at,
                fair_snapshot_id=price.snapshot_id,
                fair_captured_at=price.snapshot_at,
                side="over",
                fair_multiplicative=0.1 + 0.2,  # Not a round number in binary.
                fair_power=0.55,
                value=0.04,
                flagged=True,
                minimum_value=0.03,
                result=result,
                actual_value=30 if graded else None,
                graded_at=NOW if graded else None,
            )
        )
    return price


def counts(engine):
    with Session(engine) as session:
        return [session.scalar(select(func.count()).select_from(model)) for model in MOVED]


def contents(engine, model):
    table = model.__table__
    with engine.connect() as connection:
        return connection.execute(select(table).order_by(*table.primary_key)).all()


def move(live, target, *, before=BEFORE, delete_live=True):
    return {
        table.name: (table.matched, table.deleted)
        for table in move_old_rows(live, target, before=before, delete_live=delete_live)
    }


def test_copying_leaves_the_live_database_alone(clean_engine, archive_engine):
    play(clean_engine, 20)
    play(clean_engine, 1)
    before = counts(clean_engine)
    moved = move(clean_engine, archive_engine, delete_live=False)
    assert moved["prop_snapshot"] == (3, 0)
    assert counts(clean_engine) == before
    # Three readings of the old game: three runs, three prices, and one app line that never changed.
    assert counts(archive_engine) == [3, 3, 3, 3, 1, 1]


def test_old_rows_move_and_recent_ones_stay(clean_engine, archive_engine):
    play(clean_engine, 20)
    play(clean_engine, 15)
    play(clean_engine, 13)
    everything = {model: contents(clean_engine, model) for model in MOVED}
    moved = move(clean_engine, archive_engine)
    assert moved["prop_snapshot"] == (6, 6)
    assert counts(clean_engine) == [3, 3, 3, 3, 1, 1]
    for model in MOVED:
        in_archive, in_live = contents(archive_engine, model), contents(clean_engine, model)
        assert in_archive + in_live == everything[model]
        assert in_archive and in_live
    # The games stay, because later rows of the same source can point to them.
    assert contents(archive_engine, Game) == contents(clean_engine, Game)

    assert set(move(clean_engine, archive_engine).values()) == {(0, 0)}
    assert counts(archive_engine) == [6, 6, 6, 6, 2, 2]


def test_old_prices_of_a_game_that_is_still_to_come_stay(clean_engine, archive_engine):
    """A price is only saved when it changes, so the one from weeks ago can still be the current one."""
    play(clean_engine, 20)
    with clean_engine.begin() as connection:
        connection.execute(Game.__table__.update().values(starts_at=NOW + timedelta(days=1)))  # Postponed.
    move(clean_engine, archive_engine)
    # Two of the three board readings saved no line, so nothing needs them.
    assert (counts(clean_engine), counts(archive_engine)) == ([3, 3, 1, 3, 1, 1], [3, 0, 3, 0, 0, 0])


def test_missed_nights_are_made_up_by_the_next_run(clean_engine, archive_engine):
    for days_ago in (16, 15, 14, 13):
        play(clean_engine, days_ago)
    asleep_since = BEFORE - timedelta(days=1, hours=12)
    assert move(clean_engine, archive_engine, before=asleep_since)["prop_snapshot"] == (3, 3)
    awake = BEFORE + timedelta(days=2)
    assert move(clean_engine, archive_engine, before=awake)["prop_snapshot"] == (9, 9)
    assert (counts(clean_engine), counts(archive_engine)[3]) == ([0] * 6, 12)


def test_many_batches(clean_engine, archive_engine, monkeypatch):
    monkeypatch.setattr(archive, "BATCH_SIZE", 2)
    play(clean_engine, 20, readings=7)
    everything = {model: contents(clean_engine, model) for model in MOVED}
    assert move(clean_engine, archive_engine)["prop_snapshot"] == (7, 7)
    assert {model: contents(archive_engine, model) for model in MOVED} == everything
    assert counts(clean_engine) == [0] * 6


def test_a_bet_that_is_not_graded_stays_with_its_prices(clean_engine, archive_engine):
    play(clean_engine, 20, result="pending")
    move(clean_engine, archive_engine)
    # Only the price the bet was rated at is left, with the run that read it.
    assert counts(clean_engine) == [1, 0, 0, 1, 0, 1]
    assert counts(archive_engine) == [3, 3, 3, 3, 1, 0]

    with clean_engine.begin() as connection:
        connection.execute(PracticeBet.__table__.update().values(result="void", graded_at=NOW))
    move(clean_engine, archive_engine)
    assert (counts(clean_engine), counts(archive_engine)) == ([0] * 6, [3, 3, 3, 3, 1, 1])


def log_pick(engine, price, result):
    graded = result != "pending"
    with engine.begin() as connection:
        connection.execute(
            PracticePick.__table__.insert().values(
                board_line_id=connection.scalar(select(func.max(BoardLine.id))),
                fair_snapshot_id=price.snapshot_id,
                fair_captured_at=price.snapshot_at,
                side="over",
                fair_multiplicative=0.1 + 0.2,
                fair_power=0.55,
                needs=0.5345,
                result=result,
                actual_value=30 if graded else None,
                graded_at=NOW if graded else None,
            )
        )


def test_an_app_pick_moves_with_its_line_and_fair_price_once_graded(clean_engine, archive_engine):
    log_pick(clean_engine, play(clean_engine, 20), "pending")
    [pick], [line] = contents(clean_engine, PracticePick), contents(clean_engine, BoardLine)
    moved = move(clean_engine, archive_engine)
    assert (moved["practice_pick"], moved["practice_bet"]) == ((0, 0), (1, 1))
    assert (contents(clean_engine, PracticePick), contents(clean_engine, BoardLine)) == ([pick], [line])
    assert counts(clean_engine) == [
        1,
        0,
        1,
        1,
        1,
        0,
    ]  # Its line and fair price, with the runs that read them.

    with clean_engine.begin() as connection:
        connection.execute(PracticePick.__table__.update().values(result="void", graded_at=NOW))
    [pick] = contents(clean_engine, PracticePick)
    assert move(clean_engine, archive_engine)["practice_pick"] == (1, 1)
    assert (contents(archive_engine, PracticePick), contents(clean_engine, PracticePick)) == ([pick], [])
    assert counts(clean_engine) == [0] * 6


def test_prices_and_lines_of_a_real_slip_stay(clean_engine, archive_engine):
    price = play(clean_engine, 20)
    with Session(clean_engine) as session, session.begin():
        line = session.scalars(select(BoardLine)).one()
        player, stat = Player(full_name="Jayson Tatum"), StatType(key="points", name="Points")
        session.add_all([player, stat])
        session.flush()
        leg = SlipLeg(
            leg_no=1,
            board_line_id=line.id,
            player_id=player.id,
            stat_type_id=stat.id,
            side="over",
            line=Decimal("27.5"),
            fair_probability=0.55,
            devig_method="power",
        )
        session.add(
            Slip(
                source_id=session.get(BoardImport, line.board_import_id).source_id,
                placed_at=NOW,
                payout_type="all_or_nothing",
                payout_schedule={"1": 2.0},
                stake=Decimal("10"),
                legs=[leg],
            )
        )
        session.flush()
        session.add(
            SlipLegQuote(
                slip_leg_id=leg.id,
                prop_snapshot_id=price.snapshot_id,
                role="entry",
                snapshot_captured_at=price.snapshot_at,
            )
        )
    move(clean_engine, archive_engine)
    assert counts(clean_engine) == [1, 0, 1, 1, 1, 0]
    assert counts(archive_engine) == [3, 3, 3, 3, 1, 1]


def test_nothing_in_a_table_is_deleted_when_its_copy_is_missing_a_row(
    clean_engine, archive_engine, monkeypatch
):
    play(clean_engine, 20)
    rows, copy = contents(clean_engine, GameRead), archive._copy
    with monkeypatch.context() as patch:
        patch.setattr(archive, "_copy", lambda c, t, r: copy(c, t, r[1:] if t.name == "game_read" else r))
        with pytest.raises(ArchiveError, match="game_read: the copy is not the same"):
            move(clean_engine, archive_engine)
    assert contents(clean_engine, GameRead) == rows
    move(clean_engine, archive_engine)
    assert contents(archive_engine, GameRead) == rows


def test_nothing_is_deleted_when_the_archive_stops_answering(clean_engine, archive_engine, monkeypatch):
    play(clean_engine, 20)
    before, copy = counts(clean_engine), archive._copy

    def stop(connection, table, rows):
        if table.name == "practice_bet":
            raise ConnectionError("The disk is full")
        copy(connection, table, rows)

    monkeypatch.setattr(archive, "_copy", stop)
    with pytest.raises(ConnectionError):
        move(clean_engine, archive_engine)
    assert counts(clean_engine) == before


@pytest.mark.parametrize(
    ("table", "change"),
    [
        ("practice_bet", "NEW.fair_multiplicative := NEW.fair_multiplicative + 1e-15"),
        ("prop_snapshot", "NEW.over_price := NEW.over_price - 1"),
        ("game_read", "NEW.read_at := NEW.read_at + interval '1 microsecond'"),
        ("board_line", "NEW.over_multiplier := NULL"),
        ("collector_run", "NEW.error := ''"),
    ],
)
def test_nothing_in_a_table_is_deleted_when_its_copy_differs(clean_engine, archive_engine, table, change):
    """The smallest difference in one value has to stop it."""
    play(clean_engine, 20)
    rows = contents(clean_engine, next(model for model in MOVED if model.__tablename__ == table))
    with archive_engine.begin() as connection:
        body = f"BEGIN {change}; RETURN NEW; END"
        connection.execute(text(f"CREATE FUNCTION damage() RETURNS trigger LANGUAGE plpgsql AS $$ {body} $$"))
        connection.execute(
            text(f"CREATE TRIGGER damage BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION damage()")
        )
    try:
        with pytest.raises(ArchiveError, match=f"{table}: the copy is not the same"):
            move(clean_engine, archive_engine)
    finally:
        with archive_engine.begin() as connection:
            connection.execute(text("DROP FUNCTION damage CASCADE"))
    model = next(model for model in MOVED if model.__tablename__ == table)
    assert contents(clean_engine, model) == rows

    # Whatever was already deleted is in the archive, and the next night finishes the job.
    move(clean_engine, archive_engine)
    assert (counts(clean_engine), counts(archive_engine)) == ([0] * 6, [3, 3, 3, 3, 1, 1])
    assert contents(archive_engine, model) == rows


def test_empty_months_are_dropped_from_the_live_database(clean_engine, archive_engine):
    def months(engine):
        with engine.connect() as connection:
            names = (
                "SELECT inhrelid::regclass::text FROM pg_inherits WHERE inhparent = 'prop_snapshot'::regclass"
            )
            return set(connection.scalars(text(names)))

    play(clean_engine, 60)
    play(clean_engine, 40, result="pending")
    play(clean_engine, 1)
    move(clean_engine, archive_engine)
    assert "prop_snapshot_2026_10" not in months(clean_engine)
    assert {"prop_snapshot_2026_11", "prop_snapshot_2026_12"} <= months(clean_engine)
    assert {"prop_snapshot_2026_10", "prop_snapshot_2026_11"} <= months(archive_engine)


def test_databases_at_different_migrations_are_refused(clean_engine, archive_engine):
    play(clean_engine, 20)
    with archive_engine.begin() as connection:
        head = connection.scalar(text("SELECT version_num FROM alembic_version"))
        connection.execute(text("UPDATE alembic_version SET version_num = '0005'"))
    try:
        with pytest.raises(ArchiveError, match="the archive at 0005"):
            move(clean_engine, archive_engine)
    finally:
        with archive_engine.begin() as connection:
            connection.execute(text("UPDATE alembic_version SET version_num = :head"), {"head": head})
    assert counts(archive_engine) == [0] * 6
