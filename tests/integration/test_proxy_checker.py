import asyncio
import base64
import gc
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from typing import Final

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.infra.proxy_checker import HttpProxyChecker
from app.services.models import Endpoint, Scheme

pytestmark = pytest.mark.enable_socket

type Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]

USERNAME: Final[str] = "us:er"
PASSWORD: Final[str] = "p@ss /%41"
# ":" cannot appear in a Basic user name, so HTTP proxies get a plain one.
HTTP_USERNAME: Final[str] = "user"


@pytest.fixture(scope="module")
def tls(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """Create server and client contexts around a self-signed certificate."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    names = [x509.DNSName("target.test"), x509.IPAddress(ip_address("127.0.0.1"))]
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path: Path = tmp_path_factory.mktemp("tls") / "cert.pem"
    pem = serialization.Encoding.PEM
    path.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + certificate.public_bytes(pem)
    )
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(path)
    return server, ssl.create_default_context(cafile=str(path))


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


def http_proxy(port: int) -> Handler:
    """Build a CONNECT proxy that requires Basic credentials."""
    expected = base64.b64encode(f"{HTTP_USERNAME}:{PASSWORD}".encode()).decode()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = (await reader.readuntil(b"\r\n\r\n")).decode()
        assert request.startswith("CONNECT target.test:443 ")
        if f"Basic {expected}" not in request:
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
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


@pytest.mark.parametrize("scheme", ["http", "https", "socks5"])
async def test_check_through_a_real_proxy(
    scheme: Scheme, tls: tuple[ssl.SSLContext, ssl.SSLContext]
) -> None:
    server_tls, client_tls = tls
    checker = HttpProxyChecker("https://target.test/", 20, client_tls)
    username = USERNAME if scheme == "socks5" else HTTP_USERNAME

    async with serve(target, server_tls) as target_port:
        handler = (socks_proxy if scheme == "socks5" else http_proxy)(target_port)
        async with serve(handler, server_tls if scheme == "https" else None) as port:
            good = Endpoint(scheme, "127.0.0.1", port, username, PASSWORD)
            bad = Endpoint(scheme, "127.0.0.1", port, username, "wrong")

            accepted = await checker.check(good)
            rejected = await checker.check(bad)

    assert (accepted.status, accepted.external_ip, accepted.error) == ("ok", "203.0.113.7", None)
    assert (rejected.status, rejected.error) == ("failed", "proxy")


@pytest.fixture(autouse=True)
def report_leaked_sockets() -> Iterator[None]:
    """Collect garbage inside the test, so a leaked socket fails the test that leaked it."""
    yield
    gc.collect()


async def test_closed_port_is_a_connection_failure() -> None:
    async with serve(target) as port:
        pass

    result = await HttpProxyChecker("https://target.test/", 20).check(
        Endpoint("http", "127.0.0.1", port)
    )

    assert result.error == "connection"


@pytest.mark.parametrize("scheme", ["http", "socks5"])
async def test_silent_proxy_times_out_and_its_connection_is_closed(scheme: Scheme) -> None:
    closed = asyncio.Event()

    async def silent(reader: asyncio.StreamReader, _: asyncio.StreamWriter) -> None:
        await reader.read()
        closed.set()

    async with serve(silent) as port:
        endpoint = Endpoint(scheme, "127.0.0.1", port, "user", "password")
        result = await HttpProxyChecker("https://target.test/", 1).check(endpoint)
        await closed.wait()

    assert result.error == "timeout"
