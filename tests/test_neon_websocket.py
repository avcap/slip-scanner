import asyncio
import threading

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import OperationalError
from websockets.asyncio.server import ServerConnection, serve

from slip_scanner import neon_websocket
from slip_scanner.config import load_settings

NEON = "postgresql://someone:secret@ep-quiet-sun-123.us-east-2.aws.neon.tech/neondb"


def fake_neon(postgres_host: str, postgres_port: int) -> int:
    """A WebSocket server that carries each connection to a Postgres server, like Neon's. Returns its port."""
    loop = asyncio.new_event_loop()

    async def carry(websocket: ServerConnection) -> None:
        reader, writer = await asyncio.open_connection(postgres_host, postgres_port)

        async def up() -> None:
            async for message in websocket:
                writer.write(message if isinstance(message, bytes) else message.encode())
                await writer.drain()
            writer.close()

        async def down() -> None:
            while data := await reader.read(65536):
                await websocket.send(data)
            await websocket.close()

        tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()

    async def start():
        return await serve(carry, "127.0.0.1", 0, max_size=None, compression=None)

    server = loop.run_until_complete(start())
    threading.Thread(target=loop.run_forever, daemon=True).start()
    return list(server.sockets)[0].getsockname()[1]


def test_the_url_points_at_the_relay_without_its_own_tls(monkeypatch):
    monkeypatch.setattr(neon_websocket, "_start_relay", lambda address, host: 5555)
    url = neon_websocket.through_websocket.__wrapped__(f"{NEON}?sslmode=require&channel_binding=require&x=1")

    assert url == "postgresql://someone:secret@127.0.0.1:5555/neondb?x=1&sslmode=disable"


def test_the_relay_carries_a_real_database_connection(alembic_config, monkeypatch):
    test_url = make_url(alembic_config.attributes["database_url"])
    port = fake_neon(test_url.host or "localhost", test_url.port or 5432)
    monkeypatch.setattr(neon_websocket, "websocket_address", lambda host: f"ws://127.0.0.1:{port}/v2")
    as_neon = test_url.set(host="ep-quiet-sun-123.us-east-2.aws.neon.tech", port=None)

    url = neon_websocket.through_websocket.__wrapped__(as_neon.render_as_string(hide_password=False))
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT current_database()")).scalar_one() == test_url.database
            total = connection.execute(text("SELECT sum(n) FROM generate_series(1, 100000) n")).scalar_one()
            assert total == 5000050000
    finally:
        engine.dispose()


def test_a_websocket_that_cannot_be_reached_fails_the_connection(monkeypatch, capfd):
    monkeypatch.setattr(neon_websocket, "websocket_address", lambda host: "ws://127.0.0.1:9/v2")
    engine = create_engine(
        neon_websocket.through_websocket.__wrapped__(NEON).replace("postgresql:", "postgresql+psycopg:")
    )

    with pytest.raises(OperationalError):
        engine.connect()
    assert "Could not reach the database over its WebSocket" in capfd.readouterr().err


@pytest.mark.parametrize(
    ("cloud", "url", "relayed"),
    [
        ("1", NEON, True),
        ("", NEON, False),
        ("1", "postgresql://someone@localhost:5432/slip_scanner_dev", False),
    ],
)
def test_only_cloud_sessions_reach_neon_over_the_websocket(monkeypatch, cloud, url, relayed):
    monkeypatch.setenv("SLIP_SCANNER_CLOUD", cloud)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(neon_websocket, "through_websocket", lambda url: "postgresql+psycopg://relay")

    database_url = load_settings().database_url

    assert (database_url == "postgresql+psycopg://relay") is relayed
    if not relayed:
        assert database_url == url.replace("postgresql:", "postgresql+psycopg:")
