import asyncio
import ipaddress
import ssl
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final, Protocol, cast, final

import httpx2
import structlog

from app.core.metrics import PROXY_CHECK_DURATION, PROXY_CHECKS
from app.services.models import CheckError, CheckResult, Endpoint

logger = structlog.get_logger()

# The longest textual IP address has 45 characters; a longer body is not an address.
MAX_BODY: Final[int] = 64

OK: Final[int] = 200
PROXY_AUTHENTICATION_REQUIRED: Final[int] = 407


@final
class UnexpectedResponseError(Exception):
    """Report a check response that is not a plain IP address."""


def parse_ip(body: bytes) -> str:
    """Return the normalized address in a response body."""
    try:
        return str(ipaddress.ip_address(body.decode("ascii").strip()))
    except ValueError as exc:
        raise UnexpectedResponseError from exc


def classify(exc: Exception) -> CheckError:
    """Reduce an exception to a category that is safe to store and show."""
    match exc:
        case TimeoutError() | httpx2.TimeoutException():
            return "timeout"
        case httpx2.ProxyError():
            return "proxy"
        case UnexpectedResponseError():
            return "response"
        case _:
            return "connection"


class Closable(Protocol):
    """Represent a network stream of the HTTP library."""

    async def aclose(self) -> None:
        """Release the socket; closing twice is harmless."""
        ...


@final
class ConnectionTracker:
    """Close connections that the HTTP library abandons.

    httpcore2 does not close the connection to a SOCKS proxy whose handshake fails or times out.
    """

    def __init__(self) -> None:
        self._streams: list[Closable] = []

    async def trace(self, event: str, info: Mapping[str, object]) -> None:
        """Remember each opened connection; the library calls this for every network event."""
        if event.endswith(".connect_tcp.complete"):
            self._streams.append(cast("Closable", info["return_value"]))

    async def aclose(self) -> None:
        """Close every connection opened during the request."""
        for stream in self._streams:
            await stream.aclose()


@final
class HttpProxyChecker:
    """Request a service that returns the caller's IP address through the checked proxy."""

    def __init__(self, url: str, timeout: float, ssl_context: ssl.SSLContext | None = None) -> None:
        self._url = url
        self._timeout = timeout
        self._ssl_context = ssl_context or httpx2.create_ssl_context()

    async def _fetch_ip(self, endpoint: Endpoint, connections: ConnectionTracker) -> str:
        auth = None
        if endpoint.username is not None:
            auth = (endpoint.username, endpoint.password or "")
        proxy = httpx2.Proxy(
            f"{endpoint.scheme}://{endpoint.address}",
            auth=auth,
            ssl_context=self._ssl_context if endpoint.scheme == "https" else None,
        )
        async with (
            httpx2.AsyncClient(
                proxy=proxy,
                verify=self._ssl_context,
                timeout=self._timeout,
                trust_env=False,
            ) as client,
            client.stream(
                "GET",
                self._url,
                headers={"Accept-Encoding": "identity"},
                extensions={"trace": connections.trace},
            ) as response,
        ):
            if response.status_code == PROXY_AUTHENTICATION_REQUIRED:
                raise httpx2.ProxyError("Proxy authentication failed")
            if response.status_code != OK:
                raise UnexpectedResponseError

            body = b""
            async for chunk in response.aiter_raw():
                body += chunk
                if len(body) > MAX_BODY:
                    raise UnexpectedResponseError
        return parse_ip(body)

    async def check(self, endpoint: Endpoint) -> CheckResult:
        """Measure one request; every failure becomes a result."""
        connections = ConnectionTracker()
        started = time.perf_counter()
        external_ip: str | None = None
        error: CheckError | None = None
        try:
            # The client timeout applies to each network step, this one to the whole check.
            async with asyncio.timeout(self._timeout):
                external_ip = await self._fetch_ip(endpoint, connections)
        except Exception as exc:  # noqa: BLE001 - any failure means the proxy is unusable
            error = classify(exc)
            # Exception text may contain addresses or credentials, so only its type is logged.
            logger.debug("proxy_check_failed", error=error, exception_type=type(exc).__name__)
        elapsed = time.perf_counter() - started
        await connections.aclose()

        PROXY_CHECKS.labels(result=error or "ok").inc()
        PROXY_CHECK_DURATION.observe(elapsed)
        return CheckResult(
            status="ok" if error is None else "failed",
            checked_at=datetime.now(UTC),
            latency_ms=round(elapsed * 1000) if error is None else None,
            external_ip=external_ip,
            error=error,
        )
