import asyncio
from collections.abc import AsyncIterator
from typing import Final

import httpx2
import pytest
from prometheus_client import REGISTRY

from app.infra.proxy_checker import HttpProxyChecker, classify
from app.services.models import CheckError, Endpoint

# Real HTTP, HTTPS and SOCKS5 proxies are covered by tests/integration/test_proxy_checker.py.

ENDPOINT: Final[Endpoint] = Endpoint("https", "proxy.test", 443, "user", "s3cret")


def respond(status: int, body: str) -> httpx2.MockTransport:
    """Answer with a body that is streamed, as a network response is."""

    async def stream() -> AsyncIterator[bytes]:
        yield body.encode()

    return httpx2.MockTransport(lambda _: httpx2.Response(status, content=stream()))


def use_handler(monkeypatch: pytest.MonkeyPatch, handler: httpx2.MockTransport) -> None:
    """Answer every request from a handler instead of the network."""
    original = httpx2.AsyncClient

    def client(*, proxy: httpx2.Proxy, **_: object) -> httpx2.AsyncClient:
        assert proxy.auth == ("user", "s3cret")
        return original(transport=handler)

    monkeypatch.setattr(httpx2, "AsyncClient", client)


async def test_successful_check_reports_the_external_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    use_handler(monkeypatch, respond(200, "203.0.113.7\n"))
    before = REGISTRY.get_sample_value("app_proxy_checks_total", {"result": "ok"}) or 0

    result = await HttpProxyChecker("https://ip.test", 5).check(ENDPOINT)

    assert (result.status, result.external_ip, result.error) == ("ok", "203.0.113.7", None)
    assert result.latency_ms is not None
    assert result.checked_at is not None
    assert REGISTRY.get_sample_value("app_proxy_checks_total", {"result": "ok"}) == before + 1


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (200, "<html>login</html>", "response"),
        pytest.param(200, "1" * 1000, "response", id="long-body"),
        (200, "ÿ", "response"),
        (302, "", "response"),
        (407, "", "proxy"),
    ],
)
async def test_unexpected_response_is_a_failure(
    monkeypatch: pytest.MonkeyPatch, status: int, body: str, error: CheckError
) -> None:
    use_handler(monkeypatch, respond(status, body))

    result = await HttpProxyChecker("https://ip.test", 5).check(ENDPOINT)

    assert (result.status, result.error, result.external_ip) == ("failed", error, None)
    assert result.latency_ms is None


async def test_check_is_bounded_by_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hang(_: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError

    use_handler(monkeypatch, httpx2.MockTransport(hang))

    assert (await HttpProxyChecker("https://ip.test", 0.01).check(ENDPOINT)).error == "timeout"


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (httpx2.ConnectTimeout("x"), "timeout"),
        (httpx2.ProxyError("x"), "proxy"),
        (httpx2.ConnectError("x"), "connection"),
        (UnicodeError("x"), "connection"),
    ],
)
def test_exceptions_are_classified(exc: Exception, error: CheckError) -> None:
    assert classify(exc) == error
