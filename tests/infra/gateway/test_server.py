import asyncio
import errno
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Final
from unittest.mock import AsyncMock, MagicMock

import pytest
from prometheus_client import REGISTRY

from app.config import GatewaySettings
from app.infra.gateway import relay, server
from app.infra.gateway.relay import Stream
from app.infra.gateway.server import Gateway
from app.services.models import Endpoint, Group, Proxy, Scheme
from app.services.routing import Route
from tests.contracts.unit_of_work import make_consumer, make_group, make_proxy

# TCP, TLS and real listeners are covered by tests/integration/test_gateway.py.

type Handler = Callable[[Stream], Awaitable[None]]

PORT: Final[int] = 8080
GROUP: Final[Group] = make_group(port=PORT)
CONNECT: Final[bytes] = b"CONNECT a.test:443 HTTP/1.1\r\n\r\n"
GET: Final[bytes] = b"GET http://a.test/x HTTP/1.1\r\n\r\n"
POST: Final[bytes] = b"POST http://a.test/x HTTP/1.1\r\nContent-Length: 4\r\n\r\nbody"
SOCKS: Final[bytes] = b"\x05\x01\x00\x05\x01\x00\x03\x06a.test\x01\xbb"
ESTABLISHED: Final[bytes] = b"HTTP/1.1 200 Connection established\r\n\r\n"


async def open_pair() -> tuple[Stream, Stream]:
    """Connect two streams without the network."""
    left, right = socket.socketpair()
    return (
        Stream(*await asyncio.open_connection(sock=left)),
        Stream(*await asyncio.open_connection(sock=right)),
    )


class Network:
    """Run a handler for every proxy that the gateway connects to."""

    def __init__(self, proxies: Mapping[str, Handler]) -> None:
        self.proxies = proxies
        self.dialed: list[str] = []
        self.tasks: list[asyncio.Task[None]] = []

    async def connect(self, endpoint: Endpoint) -> Stream:
        self.dialed.append(endpoint.host)
        if endpoint.host not in self.proxies:
            raise ConnectionRefusedError
        near, far = await open_pair()

        async def run() -> None:
            try:
                await self.proxies[endpoint.host](far)
            finally:
                await far.close()

        self.tasks.append(asyncio.create_task(run()))
        return near


def answer(reply: bytes, expected: bytes = b"") -> Handler:
    """Reply once to a request head, then finish."""

    async def handle(stream: Stream) -> None:
        head = await stream.reader.readuntil(b"\r\n\r\n")
        assert expected in head
        stream.writer.write(reply)
        await stream.writer.drain()

    return handle


async def hang(stream: Stream) -> None:
    await stream.reader.read()


async def echo_tunnel(stream: Stream) -> None:
    """Accept an HTTP tunnel and return what arrives after the first tunnelled bytes."""
    await stream.reader.readuntil(b"\r\n\r\n")
    stream.writer.write(b"HTTP/1.1 200 OK\r\n\r\nhello ")
    stream.writer.write(await stream.reader.read())


def proxy(host: str, scheme: Scheme = "http") -> Proxy:
    return make_proxy(host, endpoint=Endpoint(scheme, host, 1080, "user", "s3cret"))


@asynccontextmanager
async def gateway(
    proxies: Mapping[str, Handler], *served: Proxy, **settings: float
) -> AsyncIterator[tuple[Gateway, Network]]:
    """Build a gateway with one route and no listener."""
    network = Network(proxies)
    options = GatewaySettings.model_validate({"connect_timeout": 5, "idle_timeout": 5, **settings})
    instance = Gateway(options, network.connect)
    instance._routes = {PORT: Route(PORT, GROUP, served)}
    yield instance, network
    await asyncio.gather(*network.tasks)


async def talk(instance: Gateway, data: bytes, *, eof: bool = True) -> bytes:
    """Send bytes as a client and return everything the gateway answers."""
    near, far = await open_pair()
    serving = asyncio.create_task(instance.handle(far, PORT))
    near.writer.write(data)
    if eof:
        near.writer.write_eof()
    reply = await near.reader.read()
    await serving
    await near.close()
    return reply


def count(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(f"app_gateway_{name}", labels) or 0


async def test_connect_tunnel_keeps_early_bytes_and_half_close() -> None:
    labels = {"protocol": "connect", "result": "ok"}
    before = count("connections_total", **labels)

    async with gateway({"a": echo_tunnel}, proxy("a")) as (instance, _):
        assert await talk(instance, CONNECT + b"world") == ESTABLISHED + b"hello world"

    assert count("connections_total", **labels) == before + 1
    assert count("connections_active") == 0


async def socks_server(stream: Stream) -> None:
    """Accept user name authentication and one tunnel."""
    assert await stream.reader.readexactly(4) == b"\x05\x02\x00\x02"
    stream.writer.write(b"\x05\x02")
    assert await stream.reader.readexactly(13) == b"\x01\x04user\x06s3cret"[:13]
    stream.writer.write(b"\x01\x00")
    assert await stream.reader.readexactly(13) == b"\x05\x01\x00\x03\x06a.test\x01\xbb"
    stream.writer.write(b"\x05\x00\x00\x01" + bytes(6))
    stream.writer.write(await stream.reader.read())


async def test_socks_client_through_a_socks_proxy() -> None:
    async with gateway({"a": socks_server}, proxy("a", "socks5")) as (instance, _):
        reply = await talk(instance, SOCKS + b"ping")

    assert reply == b"\x05\x00" + b"\x05\x00\x00\x01" + bytes(6) + b"ping"


@pytest.mark.parametrize("address", [b"\x01\xc0\x00\x02\x01", b"\x04" + bytes(15) + b"\x01"])
async def test_socks_proxy_receives_ip_addresses(address: bytes) -> None:
    async def no_login(stream: Stream) -> None:
        assert await stream.reader.readexactly(3) == b"\x05\x01\x00"
        stream.writer.write(b"\x05\x00")
        assert await stream.reader.readexactly(len(address) + 5) == (
            b"\x05\x01\x00" + address + b"\x00\x50"
        )
        stream.writer.write(b"\x05\x00\x00\x03\x01x\x00\x00")

    served = make_proxy("a", endpoint=Endpoint("socks5", "a", 1080))
    async with gateway({"a": no_login}, served) as (instance, _):
        reply = await talk(instance, b"\x05\x01\x00\x05\x01\x00" + address + b"\x00\x50")

    assert reply[2:4] == b"\x05\x00"


async def test_plain_http_is_sent_in_absolute_form_and_closed() -> None:
    response = b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nContent-Length: 2\r\n\r\nok"
    handler = answer(
        b"HTTP/1.1 103 Early Hints\r\n\r\n" + response,
        b"GET http://a.test/x HTTP/1.1\r\nHost: a.test\r\nProxy-Authorization: Basic ",
    )

    async with gateway({"a": handler}, proxy("a")) as (instance, _):
        reply = await talk(instance, GET, eof=False)

    assert reply == (
        b"HTTP/1.1 103 Early Hints\r\n\r\n"
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
    )


async def test_request_body_is_forwarded() -> None:
    async def read_body(stream: Stream) -> None:
        await stream.reader.readuntil(b"\r\n\r\n")
        assert await stream.reader.readexactly(4) == b"body"
        stream.writer.write(b"HTTP/1.1 204 No Content\r\n\r\n")

    async with gateway({"a": read_body}, proxy("a")) as (instance, _):
        reply = await talk(instance, POST, eof=False)

    assert reply.startswith(b"HTTP/1.1 204 ")


@pytest.mark.parametrize("request_bytes", [CONNECT, GET])
@pytest.mark.parametrize(
    ("first", "reason"),
    [
        (None, "connection"),
        (answer(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"), "proxy"),
        (answer(b""), "target"),
        (answer(b"garbage\r\n\r\n"), "proxy"),
    ],
    ids=["refused", "login", "closed", "garbage"],
)
async def test_next_proxy_is_used_after_a_failure(
    request_bytes: bytes, first: Handler | None, reason: str
) -> None:
    good = answer(b"HTTP/1.1 200 OK\r\n\r\n")
    proxies = {"b": good} if first is None else {"a": first, "b": good}
    before = count("attempts_total", result=reason)

    async with gateway(proxies, proxy("a"), proxy("b")) as (instance, network):
        assert b" 200 " in await talk(instance, request_bytes)
        assert network.dialed == ["a", "b"]

    assert count("attempts_total", result=reason) == before + 1


async def test_broken_proxy_is_postponed_but_an_unreachable_target_is_not_its_fault() -> None:
    unreachable = answer(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
    good = answer(b"HTTP/1.1 200 OK\r\n\r\n")

    async with gateway({"b": good}, proxy("a"), proxy("b")) as (instance, network):
        for _ in range(3):
            await talk(instance, CONNECT)
        assert network.dialed == ["a", "b", "b", "b"]

    served = proxy("a"), proxy("b")
    async with gateway({"a": unreachable, "b": good}, *served) as (instance, network):
        for _ in range(3):
            await talk(instance, CONNECT)
        assert network.dialed == ["a", "b", "b", "a", "b"]


async def test_sticky_group_leaves_a_broken_proxy_but_not_an_unreachable_target() -> None:
    unreachable = answer(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
    good = answer(b"HTTP/1.1 200 OK\r\n\r\n")
    served = proxy("a"), proxy("b")
    route = Route(PORT, replace(GROUP, sticky=True), served)

    for proxies, dialed in [
        ({"a": good, "b": good}, ["a", "a"]),
        ({"a": unreachable, "b": good}, ["a", "b", "a", "b"]),
        ({"b": good}, ["a", "b", "b"]),
    ]:
        async with gateway(proxies, *served) as (instance, network):
            instance._routes = {PORT: route}
            for _ in range(2):
                assert b" 200 " in await talk(instance, CONNECT)
            assert network.dialed == dialed


@pytest.mark.parametrize(
    "replies",
    [
        pytest.param(b"\x04\x00", id="version"),
        pytest.param(b"\x05\xff", id="method"),
        pytest.param(b"\x05\x02\x01\x01", id="password"),
        pytest.param(b"\x05\x00\x05\x05\x00\x01", id="target"),
        pytest.param(b"\x05\x00\x05\x00\x00\x09", id="address"),
    ],
)
async def test_socks_proxy_failures(replies: bytes) -> None:
    async def handle(stream: Stream) -> None:
        stream.writer.write(replies)
        await stream.reader.read()

    async with gateway({"a": handle}, proxy("a", "socks5")) as (instance, _):
        assert await talk(instance, SOCKS) == b"\x05\x00\x05\x04\x00\x01" + bytes(6)


@pytest.mark.parametrize("scheme", ["http", "socks5"])
async def test_silent_proxy_times_out(scheme: Scheme) -> None:
    async with gateway({"a": hang}, proxy("a", scheme), connect_timeout=0.05) as (instance, _):
        assert (await talk(instance, CONNECT)).startswith(b"HTTP/1.1 502 ")


async def test_attempts_are_limited() -> None:
    served = [proxy(host) for host in "abcd"]
    async with gateway({}, *served, attempts=2) as (instance, network):
        assert (await talk(instance, CONNECT)).startswith(b"HTTP/1.1 502 ")
        assert network.dialed == ["a", "b"]


async def test_unsafe_request_is_not_repeated_after_it_was_sent() -> None:
    proxies = {"a": answer(b""), "b": answer(b"")}
    async with gateway(proxies, proxy("a"), proxy("b")) as (instance, network):
        assert (await talk(instance, POST)).startswith(b"HTTP/1.1 502 ")
        assert network.dialed == ["a"]


async def test_slow_response_is_not_repeated() -> None:
    proxies = {"a": hang, "b": hang}
    async with gateway(proxies, proxy("a"), proxy("b"), idle_timeout=0.05) as (instance, network):
        assert (await talk(instance, GET)).startswith(b"HTTP/1.1 502 ")
        assert network.dialed == ["a"]


async def test_stalled_response_is_cut() -> None:
    async def stall(stream: Stream) -> None:
        stream.writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\npart")
        await stream.reader.read()

    async with gateway({"a": stall}, proxy("a"), idle_timeout=0.05) as (instance, _):
        assert (await talk(instance, GET)).endswith(b"\r\n\r\npart")


async def test_idle_tunnel_is_closed() -> None:
    async def accept(stream: Stream) -> None:
        await stream.reader.readuntil(b"\r\n\r\n")
        stream.writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        await stream.reader.read()

    async with gateway({"a": accept}, proxy("a"), idle_timeout=0.05) as (instance, _):
        assert await talk(instance, CONNECT, eof=False) == ESTABLISHED


async def test_end_of_input_closes_a_tunnel_that_cannot_be_half_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asyncio.StreamWriter, "can_write_eof", lambda _: False)
    near, client = await open_pair()
    upstream, far = await open_pair()
    near.writer.close()

    await relay.relay(client, upstream, 5)

    for stream in (near, client, upstream, far):
        await stream.close()


async def test_uncooperative_peer_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "CLOSE_TIMEOUT", 0.01)
    near, far = await open_pair()
    near.writer.write(bytes(10_000_000))

    await near.close()

    assert near.writer.transport.get_write_buffer_size() == 0
    await far.close()


@pytest.mark.parametrize(
    ("data", "reply"),
    [
        (b"GET / HTTP/1.1\r\n\r\n", b"HTTP/1.1 400 "),
        (b"GET http://a.test/" + b"x" * 70_000, b"HTTP/1.1 400 "),
        (b"\x05\x01\x02", b"\x05\xff"),
        (b"\x05\x01\x00\x05\x02\x00\x01" + bytes(5) + b"\x01", b"\x05\x00\x05\x07"),
        (b"\x05\x01\x00\x05\x01\x00\x09", b"\x05\x00\x05\x08"),
        (b"\x05\x01\x00\x05\x01\x00\x03\x01\xff\x00\x50", b"\x05\x00\x05\x08"),
        (b"", b""),
    ],
)
async def test_invalid_clients_never_reach_a_proxy(data: bytes, reply: bytes) -> None:
    async with gateway({"a": hang}, proxy("a")) as (instance, network):
        received = await talk(instance, data, eof=not data.endswith(b"xx"))
        assert network.dialed == []

    assert received.startswith(reply)
    assert bool(received) == bool(reply)


async def test_group_without_proxies_is_unavailable() -> None:
    async with gateway({}) as (instance, _):
        assert (await talk(instance, CONNECT)).startswith(b"HTTP/1.1 503 ")
        assert (await talk(instance, SOCKS))[2:4] == b"\x05\x01"


async def test_unexpected_error_is_logged_without_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    log = MagicMock()
    monkeypatch.setattr(server, "logger", log)
    monkeypatch.setattr(server, "read_request", AsyncMock(side_effect=RuntimeError("s3cret")))

    async with gateway({}) as (instance, _):
        assert await talk(instance, b"") == b""

    log.error.assert_called_once_with("gateway_connection_error", exception_type="RuntimeError")


async def test_ports_follow_the_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    log, opened = MagicMock(), {}

    async def start(_: object, host: str, port: int) -> MagicMock:
        if port == 8082:
            raise OSError(errno.EADDRINUSE, "in use")
        opened[port] = MagicMock(wait_closed=AsyncMock())
        return opened[port]

    monkeypatch.setattr(server, "logger", log)
    monkeypatch.setattr(asyncio, "start_server", start)
    instance = Gateway(GatewaySettings(shared_port=3128))
    routes = [Route(port, make_group(port=port), ()) for port in (8080, 8081, 8082)]

    await instance.apply(routes)
    await instance.apply(routes[1:])
    assert opened.keys() == {3128, 8080, 8081}
    opened[8080].close.assert_called_once_with()
    opened[8081].close.assert_not_called()
    opened[3128].close.assert_not_called()
    log.error.assert_called_once_with("gateway_port_unavailable", port=8082, errno=errno.EADDRINUSE)

    await instance.close()
    opened[8081].wait_closed.assert_awaited_once_with()


SHARED: Final[int] = 3128


async def ask(instance: Gateway, data: bytes = CONNECT) -> bytes:
    """Send a request to the shared port; the lookup ignores the address of the client."""
    near, far = await open_pair()
    peer = MagicMock(wraps=far.writer)
    peer.get_extra_info = lambda _: ("172.25.0.2", 40000)
    serving = asyncio.create_task(instance.handle(Stream(far.reader, peer), SHARED))
    near.writer.write(data)
    near.writer.write_eof()
    reply = await near.reader.read()
    await serving
    await near.close()
    return reply


async def test_shared_port_selects_the_group_by_container_name() -> None:
    lookup = AsyncMock()
    proxies = ("a", "b")
    network = Network(dict.fromkeys(proxies, echo_tunnel))
    options = GatewaySettings(shared_port=SHARED)
    instance = Gateway(options, network.connect, lookup)
    group = replace(make_group(), sticky=True)
    parser = make_consumer("parser", group_id=group.id, per_instance=True)
    bot = make_consumer("bot", group_id=group.id)
    instance._servers = {SHARED: MagicMock(wait_closed=AsyncMock())}
    await instance.apply([Route(None, group, tuple(map(proxy, proxies)), (parser, bot))])

    # Containers of the parser have their own proxies; those of the bot share one.
    names = ("parser-1", "parser-2", "parser-1", "bot-1", "bot-2")
    lookup.side_effect = [f"{name}.proxy-net" for name in names]
    for _ in names:
        assert (await ask(instance)).startswith(ESTABLISHED)
    lookup.assert_awaited_with("172.25.0.2")
    assert network.dialed == ["a", "b", "a", "a", "a"]
    assert instance.sightings.take() == {
        "parser": ("parser-1", "parser-2"),
        "bot": ("bot-1", "bot-2"),
    }

    before = count("connections_total", protocol="connect", result="unassigned")
    lookup.side_effect = ["new-1.proxy-net", None, "bad name", None]
    for _ in range(3):
        assert (await ask(instance)).startswith(b"HTTP/1.1 503 ")
    assert (await ask(instance, SOCKS))[2:4] == b"\x05\x01"
    assert count("connections_total", protocol="connect", result="unassigned") == before + 3
    assert instance.sightings.take() == {"new": ("new-1",)}
    assert len(network.dialed) == 5

    await asyncio.gather(*network.tasks)
    await instance.close()
