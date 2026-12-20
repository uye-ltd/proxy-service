import asyncio
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, final

from app.services.consumers import consumer_name
from app.services.models import CONTAINER_NAME, MAX_CONSUMER_NAME

type Lookup = Callable[[str], Awaitable[str | None]]

LOOKUP_TIMEOUT: Final[float] = 2.0


@final
@dataclass(frozen=True, slots=True)
class Client:
    """Identify the container that opened a connection and its application."""

    container: str
    consumer: str


async def reverse_lookup(address: str) -> str | None:
    """Return the host name of an address; Docker answers with `<container>.<network>`."""
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(LOOKUP_TIMEOUT):
            host, _ = await loop.getnameinfo((address, 0), socket.NI_NAMEREQD)
    except OSError:
        return None
    return host


def parse_client(host: str) -> Client | None:
    """Read the container name from a host name, or nothing when it is not a valid one."""
    container = host.rpartition(".")[0] or host
    client = Client(container, consumer_name(container))
    valid = all(
        len(name) <= MAX_CONSUMER_NAME and CONTAINER_NAME.fullmatch(name)
        for name in (client.container, client.consumer)
    )
    return client if valid else None
