import asyncio
from dataclasses import dataclass
from typing import Final, final

CHUNK: Final[int] = 64 * 1024
CLOSE_TIMEOUT: Final[float] = 5.0


@final
@dataclass(frozen=True, slots=True)
class Stream:
    """Pair the two directions of one connection."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    async def close(self) -> None:
        """Flush and close the connection, or drop it when the peer does not cooperate."""
        self.writer.close()
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT):
                await self.writer.wait_closed()
        except OSError:
            self.writer.transport.abort()


@final
class IdleTimer:
    """Extend a timeout whenever data moves."""

    def __init__(self, timeout: asyncio.Timeout, idle: float) -> None:
        self._timeout = timeout
        self._idle = idle

    def extend(self) -> None:
        """Restart the countdown unless it has already ended."""
        if not self._timeout.expired():
            self._timeout.reschedule(asyncio.get_running_loop().time() + self._idle)


async def copy(source: asyncio.StreamReader, sink: asyncio.StreamWriter, timer: IdleTimer) -> None:
    """Copy bytes until the source ends."""
    while data := await source.read(CHUNK):
        timer.extend()
        sink.write(data)
        await sink.drain()


async def relay(client: Stream, upstream: Stream, idle: float) -> None:
    """Carry bytes both ways until both sides finish, one fails, or nothing moves."""

    async def direction(source: Stream, sink: Stream, timer: IdleTimer) -> None:
        await copy(source.reader, sink.writer, timer)
        if not sink.writer.can_write_eof():
            # TLS cannot close one direction, so the end of the source ends the tunnel.
            raise ConnectionAbortedError
        sink.writer.write_eof()

    try:
        async with asyncio.timeout(idle) as timeout, asyncio.TaskGroup() as tasks:
            timer = IdleTimer(timeout, idle)
            tasks.create_task(direction(client, upstream, timer))
            tasks.create_task(direction(upstream, client, timer))
    except* OSError:
        # Closed connections and the idle timeout are ordinary ends of a tunnel.
        pass
