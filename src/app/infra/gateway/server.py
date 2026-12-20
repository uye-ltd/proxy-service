import asyncio
from collections.abc import Iterable
from typing import Final, Literal, final

import httpx2
import structlog

from app.config import GatewaySettings
from app.core.metrics import GATEWAY_ACTIVE, GATEWAY_ATTEMPTS, GATEWAY_CONNECTIONS
from app.infra.gateway.clients import Lookup, parse_client, reverse_lookup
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
from app.services.consumers import Sightings
from app.services.models import Consumer, Endpoint
from app.services.routing import Rotation, Route

type Outcome = Literal["ok", "failed", "no_proxies", "unassigned", "bad_request", "aborted"]

logger = structlog.get_logger()

UNKNOWN_PROTOCOL: Final[str] = "unknown"


def protocol_name(request: Request) -> str:
    """Return the metric label of a request."""
    return "http" if isinstance(request, HttpRequest) else request.protocol


@final
class Gateway:
    """Accept HTTP and SOCKS5 clients and forward them through the proxies of a group.

    A group port selects its group; on the shared port the container name of the client does.
    The gateway never connects to a target itself, so an unavailable group is an error.
    """

    def __init__(
        self,
        settings: GatewaySettings,
        connect: Connect | None = None,
        lookup: Lookup = reverse_lookup,
    ) -> None:
        self.sightings = Sightings()
        self._settings = settings
        self._lookup = lookup
        connect = connect or open_proxy(httpx2.create_ssl_context())
        self._dialer = Dialer(connect, settings.connect_timeout)
        self._rotation = Rotation(settings.cooldown)
        self._routes: dict[int, Route] = {}
        # The route of every assigned consumer, by name.
        self._consumers: dict[str, tuple[Route, Consumer]] = {}
        self._servers: dict[int, asyncio.Server] = {}
        self._failed_ports: set[int] = set()
        self._connections: set[asyncio.Task[None]] = set()

    async def apply(self, routes: Iterable[Route]) -> None:
        """Open and close ports to match the routes; open connections are kept."""
        routes = list(routes)
        self._routes = {route.port: route for route in routes if route.port is not None}
        self._consumers = {
            consumer.name: (route, consumer) for route in routes for consumer in route.consumers
        }

        ports = set(self._routes)
        if self._settings.shared_port is not None:
            ports.add(self._settings.shared_port)
        self._failed_ports &= ports
        for port in self._servers.keys() - ports:
            self._servers.pop(port).close()
            logger.info("gateway_port_closed", port=port)
        for port in sorted(ports - self._servers.keys()):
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
            route = self._routes.get(port)
            logger.info("gateway_port_opened", port=port, group=route.group.slug if route else None)

    async def close(self) -> None:
        """Close every port and connection."""
        servers = list(self._servers.values())
        self._servers.clear()
        self._routes.clear()
        self._consumers.clear()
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

    async def _recognise(self, client: Stream) -> tuple[Route, str | None] | None:
        """Find the route of a client of the shared port, and its container if that matters."""
        address: str = client.writer.get_extra_info("peername")[0]
        host = await self._lookup(address)
        found = parse_client(host) if host is not None else None
        if found is None:
            logger.warning("gateway_client_unknown")
            return None

        self.sightings.note(found.consumer, found.container)
        assigned = self._consumers.get(found.consumer)
        if assigned is None:
            logger.warning("gateway_client_unassigned", consumer=found.consumer)
            return None
        route, consumer = assigned
        return route, found.container if consumer.per_instance else None

    async def _serve(self, client: Stream, request: Request, port: int) -> Outcome:
        route, instance = self._routes.get(port), None
        if port == self._settings.shared_port:
            recognised = await self._recognise(client)
            if recognised is None:
                client.writer.write(refusal(request, 503))
                return "unassigned"
            route, instance = recognised
        if route is None or not route.proxies:
            client.writer.write(refusal(request, 503))
            return "no_proxies"
        return await self._try_proxies(client, request, route, instance)

    async def _try_proxies(
        self,
        client: Stream,
        request: Request,
        route: Route,
        instance: str | None,
    ) -> Outcome:
        for proxy in self._rotation.order(route, instance)[: self._settings.attempts]:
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
