import asyncio
import base64
import ipaddress
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Final, Literal, final

from app.infra.gateway.protocol import (
    HEAD_END,
    SOCKS_CONNECT,
    SOCKS_DOMAIN,
    SOCKS_IPV4,
    SOCKS_IPV6,
    SOCKS_NO_AUTH,
    SOCKS_VERSION,
    HttpRequest,
    Target,
    end_to_end,
    parse_head,
    parse_status,
    read_socks_address,
    render_head,
)
from app.infra.gateway.relay import CLOSE_TIMEOUT, IdleTimer, Stream, copy
from app.services.models import Endpoint

type Failure = Literal["timeout", "connection", "proxy", "target"]
type Connect = Callable[[Endpoint], Awaitable[Stream]]

SOCKS_PASSWORD: Final[int] = 2

PROXY_AUTHENTICATION_REQUIRED: Final[int] = 407


@final
class UpstreamError(Exception):
    """Report that a proxy could not carry a connection, without addresses or credentials."""

    def __init__(self, reason: Failure, *, final: bool = False) -> None:
        self.reason = reason
        # A final failure may have reached the target, so the request is not repeated.
        self.final = final
        super().__init__(reason)

    @property
    def blames_proxy(self) -> bool:
        """Tell a broken proxy from a target that may be unreachable through any proxy."""
        return self.reason != "target"


@asynccontextmanager
async def step(limit: float, on_timeout: Failure, on_error: Failure) -> AsyncIterator[None]:
    """Bound one step of a handshake and translate its failures."""
    try:
        async with asyncio.timeout(limit):
            yield
    except TimeoutError as exc:
        raise UpstreamError(on_timeout) from exc
    except (OSError, EOFError, asyncio.LimitOverrunError) as exc:
        raise UpstreamError(on_error) from exc
    except ValueError as exc:
        raise UpstreamError("proxy") from exc


def open_proxy(tls: ssl.SSLContext) -> Connect:
    """Return a function that opens TCP or TLS connections to proxies."""

    async def connect(endpoint: Endpoint) -> Stream:
        if endpoint.scheme != "https":
            return Stream(*await asyncio.open_connection(endpoint.host, endpoint.port))
        reader, writer = await asyncio.open_connection(
            endpoint.host,
            endpoint.port,
            ssl=tls,
            ssl_shutdown_timeout=CLOSE_TIMEOUT,
        )
        return Stream(reader, writer)

    return connect


def authorization(endpoint: Endpoint) -> str | None:
    """Build Basic credentials for an HTTP proxy."""
    if endpoint.username is None:
        return None
    credentials = f"{endpoint.username}:{endpoint.password or ''}"
    return f"Basic {base64.b64encode(credentials.encode()).decode()}"


async def connect_tunnel(stream: Stream, endpoint: Endpoint, target: Target, limit: float) -> None:
    """Open a tunnel through an HTTP proxy."""
    lines = [f"CONNECT {target.authority} HTTP/1.1", f"Host: {target.authority}"]
    credentials = authorization(endpoint)
    if credentials is not None:
        lines.append(f"Proxy-Authorization: {credentials}")

    async with step(limit, "target", "target"):
        stream.writer.write("\r\n".join([*lines, "", ""]).encode("latin-1"))
        await stream.writer.drain()
        start_line, _ = parse_head(await stream.reader.readuntil(HEAD_END))
        status = parse_status(start_line)

    if status == PROXY_AUTHENTICATION_REQUIRED:
        raise UpstreamError("proxy")
    if status // 100 != 2:  # noqa: PLR2004 - any 2xx status opens the tunnel
        raise UpstreamError("target")


def socks_address(target: Target) -> bytes:
    """Encode a target; host names are resolved by the proxy."""
    try:
        address = ipaddress.ip_address(target.host)
    except ValueError:
        host = target.host.encode("ascii")
        return bytes((SOCKS_DOMAIN, len(host))) + host
    kind = SOCKS_IPV4 if address.version == 4 else SOCKS_IPV6  # noqa: PLR2004 - IP version
    return bytes((kind,)) + address.packed


async def socks_login(stream: Stream, endpoint: Endpoint) -> None:
    """Negotiate authentication with a SOCKS5 proxy (RFC 1928, RFC 1929)."""
    methods = [SOCKS_NO_AUTH] if endpoint.username is None else [SOCKS_NO_AUTH, SOCKS_PASSWORD]
    stream.writer.write(bytes((SOCKS_VERSION, len(methods), *methods)))
    await stream.writer.drain()
    version, method = await stream.reader.readexactly(2)
    if version != SOCKS_VERSION or method not in methods:
        raise UpstreamError("proxy")

    if method == SOCKS_PASSWORD:
        username = (endpoint.username or "").encode()
        password = (endpoint.password or "").encode()
        stream.writer.write(
            bytes((1, len(username))) + username + bytes((len(password),)) + password
        )
        await stream.writer.drain()
        _, status = await stream.reader.readexactly(2)
        if status != 0:
            raise UpstreamError("proxy")


async def socks_tunnel(stream: Stream, endpoint: Endpoint, target: Target, limit: float) -> None:
    """Open a tunnel through a SOCKS5 proxy."""
    async with step(limit, "timeout", "proxy"):
        await socks_login(stream, endpoint)

    async with step(limit, "target", "target"):
        request = bytes((SOCKS_VERSION, SOCKS_CONNECT, 0)) + socks_address(target)
        stream.writer.write(request + target.port.to_bytes(2))
        await stream.writer.drain()
        _, code, _, kind = await stream.reader.readexactly(4)
        if code != 0:
            raise UpstreamError("target")
        await read_socks_address(stream.reader, kind)
        await stream.reader.readexactly(2)


@final
class Dialer:
    """Open connections to targets through proxies."""

    def __init__(self, connect: Connect, limit: float) -> None:
        self._connect = connect
        self._limit = limit

    @asynccontextmanager
    async def open(
        self,
        endpoint: Endpoint,
        target: Target,
        *,
        tunnel: bool,
    ) -> AsyncIterator[Stream]:
        """Connect to a proxy and close the connection afterwards.

        Without a tunnel, an HTTP proxy stays ready for a request in absolute form.
        """
        async with step(self._limit, "timeout", "connection"):
            stream = await self._connect(endpoint)
        try:
            if endpoint.scheme == "socks5":
                await socks_tunnel(stream, endpoint, target, self._limit)
            elif tunnel:
                await connect_tunnel(stream, endpoint, target, self._limit)
            yield stream
        finally:
            await stream.close()


async def read_response(upstream: Stream, client: Stream) -> tuple[int, bytes]:
    """Pass on interim responses and return the status and head of the final one."""
    while True:
        head = await upstream.reader.readuntil(HEAD_END)
        start_line, headers = parse_head(head)
        status = parse_status(start_line)
        if status >= 200:  # noqa: PLR2004 - 1xx responses precede the final one
            return status, render_head(start_line, end_to_end(headers))
        client.writer.write(head)


async def send_body(client: Stream, upstream: Stream, timer: IdleTimer) -> None:
    """Forward a request body; a failure also ends the response, which is handled there."""
    try:
        await copy(client.reader, upstream.writer, timer)
    except OSError:
        return


async def exchange(
    client: Stream,
    upstream: Stream,
    request: HttpRequest,
    endpoint: Endpoint,
    idle: float,
) -> None:
    """Carry one plain HTTP request; raise `UpstreamError` only before the response starts."""
    direct = endpoint.scheme == "socks5"
    credentials = None if direct else authorization(endpoint)
    body: asyncio.Task[None] | None = None
    started = False
    try:
        async with asyncio.timeout(idle) as timeout:
            timer = IdleTimer(timeout, idle)
            upstream.writer.write(request.render(absolute=not direct, authorization=credentials))
            if not request.repeatable:
                body = asyncio.create_task(send_body(client, upstream, timer))
            status, head = await read_response(upstream, client)
            if status == PROXY_AUTHENTICATION_REQUIRED and not direct:
                raise UpstreamError("proxy", final=not request.repeatable)

            started = True
            timer.extend()
            client.writer.write(head)
            await copy(upstream.reader, client.writer, timer)
    except (OSError, EOFError, ValueError, asyncio.LimitOverrunError) as exc:
        if started:
            raise
        final = isinstance(exc, TimeoutError) or not request.repeatable
        reason: Failure = "proxy" if isinstance(exc, ValueError) else "target"
        raise UpstreamError(reason, final=final) from exc
    finally:
        if body is not None:
            body.cancel()
