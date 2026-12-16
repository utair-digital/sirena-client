"""
Поведение асинхронного клиента, когда Сирена (или балансировщик перед ней)
закрывает TCP-соединение: простаивающее в пуле либо посреди ответа.
"""
import asyncio
from types import SimpleNamespace

import pytest

from utair.clients.external.sirena.base.client.async_client import AsyncClient
from utair.clients.external.sirena.base.connection import AsyncConnection, AsyncConnectionPool
from utair.clients.external.sirena.base.messaging import Header
from utair.clients.external.sirena.exceptions import SirenaEmptyResponse

HOST = "127.0.0.1"
IDLE_TIMEOUT = 0.1


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=5))


async def start_server(handler):
    server = await asyncio.start_server(handler, HOST, 0)
    return server, server.sockets[0].getsockname()[1]


async def close_idle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """ Сервер, закрывающий соединение, если клиент молчит дольше IDLE_TIMEOUT. Иначе - эхо """
    try:
        data = await asyncio.wait_for(reader.read(1024), timeout=IDLE_TIMEOUT)
        writer.write(data)
        await writer.drain()
    except asyncio.TimeoutError:
        pass
    finally:
        writer.close()


def make_client(port: int) -> AsyncClient:
    return AsyncClient(host=HOST, port=port, client_id=1, private_key="not-used")


def test_connection_closed_by_peer_is_not_connected():
    async def scenario():
        server, port = await start_server(close_idle)
        conn = AsyncConnection(HOST, port)
        await conn.connect()
        assert conn.connected

        await asyncio.sleep(IDLE_TIMEOUT * 3)

        assert not conn.connected
        server.close()

    run(scenario())


def test_pool_replaces_connection_closed_by_peer_while_idle():
    async def scenario():
        server, port = await start_server(close_idle)
        pool = AsyncConnectionPool(HOST, port, min_size=1, max_size=1)

        async with pool.get() as conn:
            stale = conn
        await asyncio.sleep(IDLE_TIMEOUT * 3)

        async with pool.get() as conn:
            assert conn is not stale
            assert conn.connected
            await conn.write(b"ping")
            assert await conn.read(4) == b"ping"

        # Протухшее соединение закрыто, а не просто забыто
        assert stale.writer is None or stale.writer.is_closing()
        server.close()

    run(scenario())


def test_read_header_on_closed_connection_raises_and_disconnects():
    async def close_at_once(reader, writer):
        writer.close()

    async def scenario():
        server, port = await start_server(close_at_once)
        conn = AsyncConnection(HOST, port)
        await conn.connect()

        with pytest.raises(SirenaEmptyResponse):
            await make_client(port)._read_header(conn)

        assert not conn.connected
        assert conn.writer is None
        server.close()

    run(scenario())


def test_read_header_closed_in_the_middle_raises_instead_of_hanging():
    async def partial_header(reader, writer):
        writer.write(b"\x00" * (Header.size // 2))
        await writer.drain()
        writer.close()

    async def scenario():
        server, port = await start_server(partial_header)
        conn = AsyncConnection(HOST, port)
        await conn.connect()

        with pytest.raises(SirenaEmptyResponse):
            await make_client(port)._read_header(conn)

        assert not conn.connected
        server.close()

    run(scenario())


def test_read_body_closed_in_the_middle_raises_instead_of_hanging():
    async def partial_body(reader, writer):
        writer.write(b"\x00" * 10)
        await writer.drain()
        writer.close()

    async def scenario():
        server, port = await start_server(partial_body)
        conn = AsyncConnection(HOST, port)
        await conn.connect()

        with pytest.raises(SirenaEmptyResponse):
            await make_client(port)._read_body(SimpleNamespace(body_len=100), conn)

        assert not conn.connected
        server.close()

    run(scenario())
