import asyncio
import ssl

import pytest

from app.infra.proxy_checker import HttpProxyChecker
from app.services.models import Endpoint, Scheme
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
