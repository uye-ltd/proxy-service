import asyncio
import socket
from unittest.mock import AsyncMock

import pytest

from app.infra.gateway import clients
from app.infra.gateway.clients import Client, parse_client, reverse_lookup


@pytest.mark.parametrize(
    ("host", "client"),
    [
        ("parser-api-2.proxy-net", Client("parser-api-2", "parser-api")),
        ("my.redis.proxy-net", Client("my.redis", "my.redis")),
        ("localhost", Client("localhost", "localhost")),
        ("_x.proxy-net", None),
        ("0123456789ab_-x.proxy-net", None),
        ("a" * 254, None),
        ("", None),
    ],
)
def test_client_is_read_from_the_host_name(host: str, client: Client | None) -> None:
    assert parse_client(host) == client


async def test_reverse_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hang(*_: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(clients, "LOOKUP_TIMEOUT", 0.01)
    lookup = AsyncMock(return_value=("parser-1.proxy-net", "0"))
    monkeypatch.setattr(asyncio.get_running_loop(), "getnameinfo", lookup, raising=False)
    assert await reverse_lookup("172.25.0.2") == "parser-1.proxy-net"
    lookup.assert_awaited_once_with(("172.25.0.2", 0), socket.NI_NAMEREQD)

    lookup.side_effect = socket.gaierror
    assert await reverse_lookup("172.25.0.2") is None
    lookup.side_effect = hang
    assert await reverse_lookup("172.25.0.2") is None
