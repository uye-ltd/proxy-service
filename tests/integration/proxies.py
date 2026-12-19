import asyncio
import base64
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Final

type Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]

USERNAME: Final[str] = "us:er"
PASSWORD: Final[str] = "p@ss /%41"
# ":" cannot appear in a Basic user name, so HTTP proxies get a plain one.
HTTP_USERNAME: Final[str] = "user"


async def close(writer: asyncio.StreamWriter) -> None:
    """Close a connection completely, so that no socket outlives the test."""
    writer.close()
    with suppress(ConnectionError, ssl.SSLError):
        await writer.wait_closed()


@asynccontextmanager
async def serve(handler: Handler, tls: ssl.SSLContext | None = None) -> AsyncIterator[int]:
    """Run a loopback server and yield its port."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await handler(reader, writer)
        except ConnectionError, asyncio.IncompleteReadError, ssl.SSLError:
            pass
        finally:
            await close(writer)

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=tls)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


async def target(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Answer like an IP echo service."""
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n203.0.113.7")
    await writer.drain()


async def tunnel(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, port: int) -> None:
    """Relay bytes to the target, whatever host the client asked for."""
    target_reader, target_writer = await asyncio.open_connection("127.0.0.1", port)

    async def copy(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
        while data := await source.read(4096):
            sink.write(data)
            await sink.drain()

    # When either side closes, the tunnel closes the other one too.
    directions = [
        asyncio.create_task(copy(reader, target_writer)),
        asyncio.create_task(copy(target_reader, writer)),
    ]
    await asyncio.wait(directions, return_when=asyncio.FIRST_COMPLETED)
    for direction in directions:
        direction.cancel()
    await asyncio.gather(*directions, return_exceptions=True)
    await close(target_writer)


def reader_of(request: str) -> asyncio.StreamReader:
    """Replay a request that has already been read."""
    reader = asyncio.StreamReader()
    reader.feed_data(request.encode())
    return reader


def http_proxy(port: int) -> Handler:
    """Build an HTTP proxy that requires Basic credentials and answers plain requests itself."""
    expected = base64.b64encode(f"{HTTP_USERNAME}:{PASSWORD}".encode()).decode()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = (await reader.readuntil(b"\r\n\r\n")).decode()
        if f"Basic {expected}" not in request:
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        if request.startswith("GET http://target.test/"):
            await target(reader_of(request), writer)
            return
        assert request.startswith("CONNECT target.test:443 ")
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        await writer.drain()
        await tunnel(reader, writer, port)

    return handle


def socks_proxy(port: int) -> Handler:
    """Build a SOCKS5 proxy that requires a user name and password (RFC 1928, RFC 1929)."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        _, count = await reader.readexactly(2)
        await reader.readexactly(count)
        writer.write(b"\x05\x02")
        _, length = await reader.readexactly(2)
        username = await reader.readexactly(length)
        password = await reader.readexactly((await reader.readexactly(1))[0])
        if (username.decode(), password.decode()) != (USERNAME, PASSWORD):
            writer.write(b"\x01\x01")
            await writer.drain()
            return
        writer.write(b"\x01\x00")
        _, _, _, kind = await reader.readexactly(4)
        assert kind == 3, "the proxy must resolve the host name"
        host = await reader.readexactly((await reader.readexactly(1))[0])
        assert host == b"target.test"
        await reader.readexactly(2)
        writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        await writer.drain()
        await tunnel(reader, writer, port)

    return handle
