import asyncio
from collections.abc import Iterable
from typing import Final, Literal, final

import httpx2
import structlog

from app.config import GatewaySettings
from app.core.metrics import GATEWAY_ACTIVE, GATEWAY_ATTEMPTS, GATEWAY_CONNECTIONS
from app.infra.gateway.protocol import (
    HttpRequest,
    Request,
    RequestError,
    acceptance,
    read_request,
    refusal,
)
from app.infra.gateway.relay import Stream, relay
from app.infra.gateway.upstream import Connect, Dialer, UpstreamError, exchange, open_proxy
from app.services.models import Endpoint
from app.services.routing import Rotation, Route

type Outcome = Literal["ok", "failed", "no_proxies", "bad_request", "aborted"]

logger = structlog.get_logger()

UNKNOWN_PROTOCOL: Final[str] = "unknown"


def protocol_name(request: Request) -> str:
    """Return the metric label of a request."""
    return "http" if isinstance(request, HttpRequest) else request.protocol


@final
class Gateway:
    """Accept HTTP and SOCKS5 clients on one port per group and forward them through proxies.

    The gateway never connects to a target itself, so an unavailable group is an error.
    """

    def __init__(self, settings: GatewaySettings, connect: Connect | None = None) -> None:
        self._settings = settings
        connect = connect or open_proxy(httpx2.create_ssl_context())
        self._dialer = Dialer(connect, settings.connect_timeout)
        self._rotation = Rotation(settings.cooldown)
        self._routes: dict[int, Route] = {}
        self._servers: dict[int, asyncio.Server] = {}
        self._failed_ports: set[int] = set()
        self._connections: set[asyncio.Task[None]] = set()

    async def apply(self, routes: Iterable[Route]) -> None:
        """Open and close ports to match the routes; open connections are kept."""
        self._routes = {route.port: route for route in routes}
        self._failed_ports &= self._routes.keys()
        for port in self._servers.keys() - self._routes.keys():
            self._servers.pop(port).close()
            logger.info("gateway_port_closed", port=port)
        for port in sorted(self._routes.keys() - self._servers.keys()):
            await self._listen(port)

    async def _listen(self, port: int) -> None:
        def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.create_task(self.handle(Stream(reader, writer), port))
            self._connections.add(task)
            task.add_done_callback(self._connections.discard)

        try:
            self._servers[port] = await asyncio.start_server(accept, self._settings.host, port)
        except OSError as exc:
            # The next refresh tries again, so only the first failure is logged.
            if port not in self._failed_ports:
                logger.error("gateway_port_unavailable", port=port, errno=exc.errno)
            self._failed_ports.add(port)
        else:
            self._failed_ports.discard(port)
            logger.info("gateway_port_opened", port=port, group=self._routes[port].group.slug)

    async def close(self) -> None:
        """Close every port and connection."""
        servers = list(self._servers.values())
        self._servers.clear()
        self._routes.clear()
        for server in servers:
            server.close()

        connections = list(self._connections)
        for connection in connections:
            connection.cancel()
        await asyncio.gather(*connections, return_exceptions=True)
        for server in servers:
            await server.wait_closed()

    async def handle(self, client: Stream, port: int) -> None:
        """Serve one client connection and close it."""
        protocol, outcome = UNKNOWN_PROTOCOL, "aborted"
        GATEWAY_ACTIVE.inc()
        try:
            async with asyncio.timeout(self._settings.connect_timeout):
                request = await read_request(client)
            protocol = protocol_name(request)
            outcome = await self._serve(client, request, port)
        except RequestError as exc:
            outcome = "bad_request"
            client.writer.write(exc.reply)
        except OSError, EOFError:
            # The client or the proxy closed the connection, or nothing moved for too long.
            pass
        except Exception as exc:  # noqa: BLE001 - one connection must not affect the others
            # Exception text may contain addresses, so only its type is logged.
            logger.error("gateway_connection_error", exception_type=type(exc).__name__)
        finally:
            GATEWAY_ACTIVE.dec()
            GATEWAY_CONNECTIONS.labels(protocol=protocol, result=outcome).inc()
            await client.close()

    async def _serve(self, client: Stream, request: Request, port: int) -> Outcome:
        route = self._routes.get(port)
        if route is None or not route.proxies:
            client.writer.write(refusal(request, 503))
            return "no_proxies"

        for proxy in self._rotation.order(route)[: self._settings.attempts]:
            try:
                await self._forward(client, request, proxy.endpoint)
            except UpstreamError as exc:
                GATEWAY_ATTEMPTS.labels(result=exc.reason).inc()
                logger.warning(
                    "gateway_attempt_failed",
                    group=route.group.slug,
                    proxy_id=str(proxy.id),
                    reason=exc.reason,
                )
                if exc.blames_proxy:
                    self._rotation.pause(proxy)
                if exc.final:
                    break
            else:
                GATEWAY_ATTEMPTS.labels(result="ok").inc()
                self._rotation.resume(proxy)
                return "ok"

        client.writer.write(refusal(request, 502))
        return "failed"

    async def _forward(self, client: Stream, request: Request, endpoint: Endpoint) -> None:
        idle = self._settings.idle_timeout
        if isinstance(request, HttpRequest):
            async with self._dialer.open(endpoint, request.target, tunnel=False) as upstream:
                await exchange(client, upstream, request, endpoint, idle)
        else:
            async with self._dialer.open(endpoint, request.target, tunnel=True) as upstream:
                client.writer.write(acceptance(request))
                await relay(client, upstream, idle)
