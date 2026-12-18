"""Neon over a secure WebSocket.

Claude Code cloud sessions let only web traffic out, so Postgres's own port (5432) is blocked there. Neon
also takes database connections over a secure WebSocket on the web port (443), which is how its serverless
driver connects. `through_websocket` starts a relay from a local port to that WebSocket, in a background
thread of this process, and returns a database URL that points at the relay. The WebSocket is encrypted, so
the connection inside it goes without its own TLS layer, as the serverless driver's does.
"""

from __future__ import annotations

import asyncio
import functools
import sys
import threading
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

# Query settings that belong to the TLS layer the WebSocket replaces.
TLS_SETTINGS = ("sslmode", "channel_binding", "sslrootcert")


def is_neon(url: str) -> bool:
    return (urlsplit(url).hostname or "").endswith(".neon.tech")


def websocket_address(host: str) -> str:
    return f"wss://{host}/v2"


@functools.cache
def through_websocket(url: str) -> str:
    """A URL for the same database, through a relay to its WebSocket. One relay per URL and process."""
    parts = urlsplit(url)
    if not parts.hostname:
        raise ValueError("the database URL has no host")
    port = _start_relay(websocket_address(parts.hostname), parts.hostname)
    query = [(key, value) for key, value in parse_qsl(parts.query) if key not in TLS_SETTINGS]
    query.append(("sslmode", "disable"))
    login, _, _ = parts.netloc.rpartition("@")
    netloc = f"{login}@127.0.0.1:{port}" if login else f"127.0.0.1:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, urlencode(query), parts.fragment))


def _start_relay(address: str, host: str) -> int:
    loop = asyncio.new_event_loop()

    async def relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with connect(address, max_size=None, compression=None) as websocket:

                async def up() -> None:
                    while data := await reader.read(65536):
                        await websocket.send(data)
                    await websocket.close()

                async def down() -> None:
                    async for message in websocket:
                        writer.write(message if isinstance(message, bytes) else message.encode())
                        await writer.drain()

                tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
                _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
        except (OSError, WebSocketException) as error:
            # The host is part of the database URL, which is never printed.
            reason = str(error).replace(host, "<database host>")[:200]
            print(f"Could not reach the database over its WebSocket: {reason}", file=sys.stderr)
        finally:
            writer.close()

    server = loop.run_until_complete(asyncio.start_server(relay, "127.0.0.1", 0))
    port: int = server.sockets[0].getsockname()[1]
    threading.Thread(target=loop.run_forever, name="neon-websocket", daemon=True).start()
    return port
