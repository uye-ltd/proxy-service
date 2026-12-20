import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Final, final
from uuid import UUID

from app.services.models import Consumer, Group, Proxy, ProxyFilter
from app.services.ports import UnitOfWork

# A container that has not connected for this long loses its own proxy of a sticky group.
INSTANCE_LIFETIME: Final[float] = 86400.0


@final
@dataclass(frozen=True, slots=True)
class Route:
    """Connect a gateway port and consumers to the enabled proxies of a group."""

    port: int | None
    group: Group
    proxies: tuple[Proxy, ...]
    consumers: tuple[Consumer, ...] = ()

    @property
    def working(self) -> int:
        """Count the proxies that passed their latest check."""
        return sum(proxy.check.status == "ok" for proxy in self.proxies)

    def paid_days_left(self, today: date) -> int | None:
        """Return the days until the earliest payment end; negative once it has passed."""
        dates = [proxy.details.paid_until for proxy in self.proxies if proxy.details.paid_until]
        return (min(dates) - today).days if dates else None


async def load_routes(unit_of_work: UnitOfWork) -> list[Route]:
    """Build a route for every group that has a gateway port or consumers."""
    async with unit_of_work:
        groups = [summary.group for summary in await unit_of_work.groups.summaries()]
        proxies = await unit_of_work.proxies.find(ProxyFilter(enabled=True))
        consumers = await unit_of_work.consumers.find_all()
    routes = [
        Route(
            group.port,
            group,
            tuple(proxy for proxy in proxies if group.id in {item.id for item in proxy.groups}),
            tuple(consumer for consumer in consumers if consumer.group_id == group.id),
        )
        for group in groups
    ]
    return [route for route in routes if route.port is not None or route.consumers]


@final
class Rotation:
    """Order the proxies of a group by turns, or keep one first, and postpone unreliable ones."""

    def __init__(self, cooldown: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._cooldown = cooldown
        self._clock = clock
        self._turns: dict[UUID, int] = {}
        # The current proxy of every sticky group, and of its containers that have their own.
        self._primary: dict[tuple[UUID, str | None], UUID] = {}
        # The latest connection of every container that has its own proxy.
        self._instances: dict[tuple[UUID, str | None], float] = {}
        # The connection version is part of the key, so an edited proxy is tried at once.
        self._paused: dict[tuple[UUID, int], float] = {}

    def pause(self, proxy: Proxy) -> None:
        """Postpone a proxy that failed to carry a connection."""
        self._paused[proxy.id, proxy.connection_version] = self._clock() + self._cooldown

    def resume(self, proxy: Proxy) -> None:
        """Forget the failure of a proxy that works again."""
        self._paused.pop((proxy.id, proxy.connection_version), None)

    def order(self, route: Route, instance: str | None = None) -> list[Proxy]:
        """Return all proxies in the order to try; failed and paused ones come last.

        In a sticky group a named instance keeps its own proxy.
        """
        now = self._clock()
        self._paused = {key: until for key, until in self._paused.items() if until > now}
        reliable: list[Proxy] = []
        postponed: list[Proxy] = []
        for proxy in route.proxies:
            paused = (proxy.id, proxy.connection_version) in self._paused
            (postponed if paused or proxy.check.status == "failed" else reliable).append(proxy)

        if route.group.sticky:
            return self._keep_primary((route.group.id, instance), reliable, postponed)
        self._primary = {
            key: primary for key, primary in self._primary.items() if key[0] != route.group.id
        }

        turn = self._turns.get(route.group.id, 0)
        self._turns[route.group.id] = turn + 1
        result: list[Proxy] = []
        for proxies in (reliable, postponed):
            start = turn % len(proxies) if proxies else 0
            result += proxies[start:] + proxies[:start]
        return result

    def _keep_primary(
        self,
        key: tuple[UUID, str | None],
        reliable: list[Proxy],
        postponed: list[Proxy],
    ) -> list[Proxy]:
        """Put the primary proxy first; only a reliable proxy replaces an unreliable one."""
        self._forget_instances()
        if key[1] is not None:
            self._instances[key] = self._clock()

        primary = self._primary.get(key)
        if reliable and primary not in {proxy.id for proxy in reliable}:
            primary = self._primary[key] = self._choose_primary(key, reliable).id
        # Sorting is stable, so the other proxies keep their order.
        return sorted(reliable + postponed, key=lambda proxy: proxy.id != primary)

    def _choose_primary(self, key: tuple[UUID, str | None], reliable: list[Proxy]) -> Proxy:
        """Take the first proxy, or for an instance the one that fewest other instances keep."""
        group_id, instance = key
        if instance is None:
            return reliable[0]
        used = Counter(
            primary
            for other, primary in self._primary.items()
            if other[0] == group_id and other[1] is not None and other != key
        )
        return min(reliable, key=lambda proxy: used[proxy.id])

    def _forget_instances(self) -> None:
        """Release the proxies of containers that stopped connecting."""
        before = self._clock() - INSTANCE_LIFETIME
        for key in [key for key, seen in self._instances.items() if seen <= before]:
            del self._instances[key]
            self._primary.pop(key, None)
