import os
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text

from slip_scanner.db.models import Base


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never contact a real site. They pass a fake transport or a fake provider instead."""

    def refuse(self, request):
        pytest.fail(f"A test tried to read {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


@pytest.fixture(scope="session")
def alembic_config():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    if not (make_url(url).database or "").endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must name a database ending in _test")
    config = Config(Path(__file__).parents[1] / "alembic.ini")
    config.attributes["database_url"] = url
    return config


@pytest.fixture(scope="session")
def engine(alembic_config):
    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")
    engine = create_engine(alembic_config.attributes["database_url"])
    yield engine
    engine.dispose()
    command.downgrade(alembic_config, "base")


def empty(engine):
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {', '.join(Base.metadata.tables)} CASCADE"))


@pytest.fixture
def clean_engine(engine):
    """For tests that commit."""
    yield engine
    empty(engine)


@pytest.fixture(scope="session")
def archive_database(alembic_config):
    """A second database, like the archive on the Mac. Created for the tests, and dropped after them."""
    live = make_url(alembic_config.attributes["database_url"])
    url = live.set(database=live.database.removesuffix("_test") + "_archive_test")
    server = create_engine(live, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    config = Config(alembic_config.config_file_name)
    config.attributes["database_url"] = url.render_as_string(hide_password=False)
    command.upgrade(config, "head")
    engine = create_engine(url)
    yield engine
    engine.dispose()
    with server.connect() as connection:
        connection.execute(text(f'DROP DATABASE "{url.database}" WITH (FORCE)'))
    server.dispose()


@pytest.fixture
def archive_engine(archive_database):
    yield archive_database
    empty(archive_database)
