import asyncio
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final, Literal

import httpx2
import pytest

from app.config import GatewaySettings
from app.infra.gateway.server import Gateway
from app.infra.gateway.upstream import open_proxy
from app.services.models import GATEWAY_PORTS, Endpoint, Group, Scheme
from app.services.routing import Route
from tests.contracts.unit_of_work import make_group, make_proxy
from tests.integration.proxies import (
    HTTP_USERNAME,
    PASSWORD,
    USERNAME,
    http_proxy,
    serve,
    socks_proxy,
    target,
)

pytestmark = pytest.mark.enable_socket

type Contexts = tuple[ssl.SSLContext, ssl.SSLContext]
type Client = Literal["http", "socks5"]

GROUP: Final[Group] = make_group()


def free_ports(count: int) -> list[int]:
    """Find unused gateway ports."""
    found = []
    for port in GATEWAY_PORTS:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                found.append(port)
        if len(found) == count:
            return found
    raise AssertionError("no free gateway ports")


def make_route(port: int, *endpoints: Endpoint) -> Route:
    return Route(port, GROUP, tuple(make_proxy(endpoint=endpoint) for endpoint in endpoints))


@asynccontextmanager
async def run_gateway(client_tls: ssl.SSLContext, *routes: Route) -> AsyncIterator[Gateway]:
    gateway = Gateway(GatewaySettings(shared_port=None), open_proxy(client_tls))
    await gateway.apply(routes)
    try:
        yield gateway
    finally:
        await gateway.close()


async def fetch(url: str, scheme: Client, port: int, client_tls: ssl.SSLContext) -> str:
    async with httpx2.AsyncClient(
        proxy=f"{scheme}://127.0.0.1:{port}", verify=client_tls, trust_env=False, timeout=20
    ) as client:
        response = await client.get(url)
    return response.raise_for_status().text


@pytest.mark.parametrize("client", ["http", "socks5"])
@pytest.mark.parametrize("scheme", ["http", "https", "socks5"])
async def test_https_through_every_kind_of_proxy(
    client: Client, scheme: Scheme, tls: Contexts
) -> None:
    server_tls, client_tls = tls
    username = USERNAME if scheme == "socks5" else HTTP_USERNAME
    [port] = free_ports(1)

    async with serve(target, server_tls) as target_port:
        handler = (socks_proxy if scheme == "socks5" else http_proxy)(target_port)
        async with serve(handler, server_tls if scheme == "https" else None) as proxy_port:
            endpoint = Endpoint(scheme, "127.0.0.1", proxy_port, username, PASSWORD)
            async with run_gateway(client_tls, make_route(port, endpoint)):
                text = await fetch("https://target.test/", client, port, client_tls)

    assert text == "203.0.113.7"


@pytest.mark.parametrize("scheme", ["http", "https", "socks5"])
async def test_plain_http_through_every_kind_of_proxy(scheme: Scheme, tls: Contexts) -> None:
    server_tls, client_tls = tls
    username = USERNAME if scheme == "socks5" else HTTP_USERNAME
    [port] = free_ports(1)

    async with serve(target) as target_port:
        handler = (socks_proxy if scheme == "socks5" else http_proxy)(target_port)
        async with serve(handler, server_tls if scheme == "https" else None) as proxy_port:
            endpoint = Endpoint(scheme, "127.0.0.1", proxy_port, username, PASSWORD)
            async with run_gateway(client_tls, make_route(port, endpoint)):
                text = await fetch("http://target.test/", "http", port, client_tls)

    assert text == "203.0.113.7"


async def test_dead_proxy_and_wrong_password_are_skipped(tls: Contexts) -> None:
    server_tls, client_tls = tls
    [port] = free_ports(1)
    async with serve(target) as closed_port:
        pass

    async with (
        serve(target, server_tls) as target_port,
        serve(http_proxy(target_port)) as proxy_port,
    ):
        route = make_route(
            port,
            Endpoint("http", "127.0.0.1", closed_port),
            Endpoint("http", "127.0.0.1", proxy_port, HTTP_USERNAME, "wrong"),
            Endpoint("http", "127.0.0.1", proxy_port, HTTP_USERNAME, PASSWORD),
        )
        async with run_gateway(client_tls, route):
            text = await fetch("https://target.test/", "http", port, client_tls)

    assert text == "203.0.113.7"


async def test_port_change_keeps_open_tunnels_and_shutdown_ends_them(tls: Contexts) -> None:
    _, client_tls = tls
    old, new = free_ports(2)

    async def silent_tunnel(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        writer.write(await reader.readexactly(4))
        await reader.read()

    async with serve(silent_tunnel) as proxy_port:
        endpoint = Endpoint("http", "127.0.0.1", proxy_port)
        async with run_gateway(client_tls, make_route(old, endpoint)) as gateway:
            reader, writer = await asyncio.open_connection("127.0.0.1", old)
            writer.write(b"CONNECT target.test:443 HTTP/1.1\r\n\r\n")
            await reader.readuntil(b"\r\n\r\n")

            await gateway.apply([make_route(new, endpoint)])
            with pytest.raises(ConnectionRefusedError):
                await asyncio.open_connection("127.0.0.1", old)
            writer.write(b"ping")
            assert await reader.readexactly(4) == b"ping"
            _, second = await asyncio.open_connection("127.0.0.1", new)
            second.close()
            await second.wait_closed()

        assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()
