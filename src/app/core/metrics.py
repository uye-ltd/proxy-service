import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS: Final[Counter] = Counter(
    "app_http_requests_total",
    "HTTP requests by method, route and status",
    ["method", "route", "status"],
)
HTTP_DURATION: Final[Histogram] = Histogram(
    "app_http_request_duration_seconds",
    "HTTP request duration by method and route",
    ["method", "route"],
)
HTTP_IN_PROGRESS: Final[Gauge] = Gauge(
    "app_http_requests_in_progress",
    "HTTP requests currently being handled",
)
STORAGE_AVAILABLE: Final[Gauge] = Gauge(
    "app_storage_available",
    "Whether a configured storage backend passed its latest readiness probe",
    ["backend"],
)
DATABASE_OPERATIONS: Final[Counter] = Counter(
    "app_database_operations_total",
    "Database operations by backend, operation and result",
    ["backend", "operation", "result"],
)
DATABASE_DURATION: Final[Histogram] = Histogram(
    "app_database_operation_duration_seconds",
    "Database operation duration by backend and operation",
    ["backend", "operation"],
)

PROXY_CHECKS: Final[Counter] = Counter(
    "app_proxy_checks_total",
    "Proxy checks by result: ok or a failure category",
    ["result"],
)
PROXY_CHECK_DURATION: Final[Histogram] = Histogram(
    "app_proxy_check_duration_seconds",
    "Duration of proxy checks",
)

GATEWAY_CONNECTIONS: Final[Counter] = Counter(
    "app_gateway_connections_total",
    "Finished gateway connections by client protocol and result",
    ["protocol", "result"],
)
GATEWAY_ATTEMPTS: Final[Counter] = Counter(
    "app_gateway_attempts_total",
    "Attempts to use a proxy for a gateway connection by result",
    ["result"],
)
GATEWAY_ACTIVE: Final[Gauge] = Gauge(
    "app_gateway_connections_active",
    "Gateway connections currently open",
)

GROUP_WORKING_PROXIES: Final[Gauge] = Gauge(
    "app_group_working_proxies",
    "Enabled proxies of a served group that passed their latest check",
    ["group"],
)
GROUP_PAID_DAYS_LEFT: Final[Gauge] = Gauge(
    "app_group_paid_days_left",
    "Days until the earliest payment end among the enabled proxies of a served group",
    ["group"],
)


@asynccontextmanager
async def observe_database_operation(backend: str, operation: str) -> AsyncIterator[None]:
    """Record an operation's duration and success or failure."""
    started = time.perf_counter()
    result = "ok"
    try:
        yield
    except Exception:
        result = "error"
        raise
    finally:
        DATABASE_OPERATIONS.labels(backend=backend, operation=operation, result=result).inc()
        DATABASE_DURATION.labels(backend=backend, operation=operation).observe(
            time.perf_counter() - started
        )
