import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, make_url, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from slip_scanner.db.models import (
    Base,
    BoardImport,
    BoardLine,
    CollectorRun,
    Game,
    Player,
    PlayerAlias,
    PropSnapshot,
    Slip,
    SlipLeg,
    SlipLegQuote,
    Source,
    Sportsbook,
    StatAlias,
    StatType,
)
from slip_scanner.db.partitions import ensure_month_partition, is_partition

URL = os.environ.get("TEST_DATABASE_URL")
NOW = datetime(2026, 1, 1, tzinfo=UTC)

pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture(scope="module")
def alembic_config():
    if not (make_url(URL).database or "").endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must name a database ending in _test")
    config = Config(Path(__file__).parents[1] / "alembic.ini")
    config.attributes["database_url"] = URL
    return config


@pytest.fixture(scope="module")
def engine(alembic_config):
    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")
    engine = create_engine(URL)
    yield engine
    engine.dispose()
    command.downgrade(alembic_config, "base")


@pytest.fixture
def session(engine):
    with Session(engine) as session:
        yield session
        session.rollback()


@pytest.fixture
def prop(session):
    """One priced prop, its board line, and everything they depend on."""
    ensure_month_partition(session.connection(), NOW)
    provider = Source(key="provider", kind="odds_provider")
    app = Source(key="app", kind="pickem_app")
    book = Sportsbook(key="book", name="Book")
    player = Player(full_name="Test Player")
    stat = StatType(key="points", name="Points")
    session.add_all([provider, app, book, player, stat])
    session.flush()
    game = Game(source_id=provider.id, external_id="g1", home_team="A", away_team="B", starts_at=NOW)
    run = CollectorRun(source_id=provider.id)
    board = BoardImport(source_id=app.id, adapter="json")
    names = [
        PlayerAlias(source_id=s.id, raw_name="Test Player", player_id=player.id) for s in (provider, app)
    ]
    stats = [StatAlias(source_id=s.id, raw_name="points", stat_type_id=stat.id) for s in (provider, app)]
    session.add_all([game, run, board, *names, *stats])
    session.flush()
    snapshot = PropSnapshot(
        collector_run_id=run.id,
        sportsbook_id=book.id,
        game_id=game.id,
        player_alias_id=names[0].id,
        stat_alias_id=stats[0].id,
        line=Decimal("24.5"),
        over_price=-130,
        under_price=100,
        captured_at=NOW,
    )
    line = BoardLine(
        board_import_id=board.id,
        player_alias_id=names[1].id,
        stat_alias_id=stats[1].id,
        game_id=game.id,
        line=Decimal("24.5"),
    )
    session.add_all([snapshot, line])
    session.flush()
    return {"app": app, "player": player, "stat": stat, "game": game, "snapshot": snapshot, "line": line}


def make_slip(prop, **overrides):
    values = {
        "source_id": prop["app"].id,
        "placed_at": NOW,
        "payout_type": "all_or_nothing",
        "payout_schedule": {"1": 2.0},
        "stake": Decimal("10.00"),
    }
    return Slip(**(values | overrides))


def make_leg(prop, **overrides):
    values = {
        "leg_no": 1,
        "board_line_id": prop["line"].id,
        "game_id": prop["game"].id,
        "player_id": prop["player"].id,
        "stat_type_id": prop["stat"].id,
        "side": "over",
        "line": Decimal("24.5"),
        "fair_probability": 0.531,
        "devig_method": "multiplicative",
    }
    return SlipLeg(**(values | overrides))


def test_migrations_match_the_models(engine, alembic_config):
    command.check(alembic_config)
    tables = {name for name in inspect(engine).get_table_names() if not is_partition(name)}
    assert tables == set(Base.metadata.tables) | {"alembic_version"}


def test_downgrade_removes_every_table(engine, alembic_config):
    command.downgrade(alembic_config, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
    command.upgrade(alembic_config, "head")


@pytest.mark.parametrize(
    ("moment", "name"),
    [
        (datetime(2026, 12, 31, 23, 59, tzinfo=UTC), "prop_snapshot_2026_12"),
        (datetime(2027, 1, 1, tzinfo=UTC), "prop_snapshot_2027_01"),
        # 10 p.m. on 31 January in New York is already February in UTC.
        (datetime(2027, 1, 31, 22, tzinfo=ZoneInfo("America/New_York")), "prop_snapshot_2027_02"),
    ],
)
def test_month_partition(session, moment, name):
    connection = session.connection()
    assert ensure_month_partition(connection, moment) == name
    assert ensure_month_partition(connection, moment) == name


def test_snapshots_land_in_their_month(session, prop):
    table = session.scalar(text("SELECT tableoid::regclass::text FROM prop_snapshot"))
    assert table == "prop_snapshot_2026_01"


def test_partitions_do_not_count_as_schema_drift(engine, alembic_config):
    with engine.begin() as connection:
        ensure_month_partition(connection, NOW)
    command.check(alembic_config)


def test_slip_round_trip(session, prop):
    slip = make_slip(prop, legs=[make_leg(prop)])
    session.add(slip)
    session.flush()
    session.add(
        SlipLegQuote(
            slip_leg_id=slip.legs[0].id,
            prop_snapshot_id=prop["snapshot"].id,
            snapshot_captured_at=prop["snapshot"].captured_at,
            role="entry",
        )
    )
    session.flush()
    session.expire_all()

    stored = session.scalars(select(Slip)).one()
    assert (stored.status, stored.stake, stored.payout_schedule) == ("open", Decimal("10.00"), {"1": 2.0})
    assert (stored.legs[0].result, stored.legs[0].fair_probability) == ("pending", 0.531)


def test_unmatched_names_can_be_stored(session, prop):
    session.add(PlayerAlias(source_id=prop["app"].id, raw_name="Unknown Player"))
    session.flush()


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"stake": Decimal("0")}, "ck_slip_stake"),
        ({"payout_type": "power"}, "ck_slip_payout_type"),
        ({"status": "settled", "payout_amount": Decimal("60")}, "ck_slip_settled_at"),
        ({"status": "settled", "settled_at": NOW}, "ck_slip_settled_payout"),
    ],
)
def test_slip_constraints(session, prop, overrides, constraint):
    session.add(make_slip(prop, **overrides))
    with pytest.raises(IntegrityError, match=constraint):
        session.flush()


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"side": "more"}, "ck_slip_leg_side"),
        ({"fair_probability": 53.1}, "ck_slip_leg_fair_probability"),
        ({"result": "won"}, "ck_slip_leg_result"),
    ],
)
def test_slip_leg_constraints(session, prop, overrides, constraint):
    session.add(make_slip(prop, legs=[make_leg(prop, **overrides)]))
    with pytest.raises(IntegrityError, match=constraint):
        session.flush()


@pytest.mark.parametrize(
    ("prices", "constraint"),
    [((None, None), "ck_prop_snapshot_has_price"), ((50, -110), "ck_prop_snapshot_over_price")],
)
def test_snapshot_price_constraints(session, prop, prices, constraint):
    existing = prop["snapshot"]
    session.add(
        PropSnapshot(
            collector_run_id=existing.collector_run_id,
            sportsbook_id=existing.sportsbook_id,
            game_id=existing.game_id,
            player_alias_id=existing.player_alias_id,
            stat_alias_id=existing.stat_alias_id,
            line=Decimal("25.5"),
            over_price=prices[0],
            under_price=prices[1],
            captured_at=NOW,
        )
    )
    with pytest.raises(IntegrityError, match=constraint):
        session.flush()
