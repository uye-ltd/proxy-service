import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import final
from uuid import UUID

from app.services.models import Group, Proxy, ProxyFilter
from app.services.ports import UnitOfWork


@final
@dataclass(frozen=True, slots=True)
class Route:
    """Connect a gateway port to the enabled proxies of its group."""

    port: int
    group: Group
    proxies: tuple[Proxy, ...]

    @property
    def working(self) -> int:
        """Count the proxies that passed their latest check."""
        return sum(proxy.check.status == "ok" for proxy in self.proxies)

    def paid_days_left(self, today: date) -> int | None:
        """Return the days until the earliest payment end; negative once it has passed."""
        dates = [proxy.details.paid_until for proxy in self.proxies if proxy.details.paid_until]
        return (min(dates) - today).days if dates else None


async def load_routes(unit_of_work: UnitOfWork) -> list[Route]:
    """Build a route for every group that has a gateway port."""
    async with unit_of_work:
        groups = [summary.group for summary in await unit_of_work.groups.summaries()]
        proxies = await unit_of_work.proxies.find(ProxyFilter(enabled=True))
    return [
        Route(
            group.port,
            group,
            tuple(proxy for proxy in proxies if group.id in {item.id for item in proxy.groups}),
        )
        for group in groups
        if group.port is not None
    ]


@final
class Rotation:
    """Order the proxies of a group by turns, or keep one first, and postpone unreliable ones."""

    def __init__(self, cooldown: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._cooldown = cooldown
        self._clock = clock
        self._turns: dict[UUID, int] = {}
        # The current proxy of every sticky group.
        self._primary: dict[UUID, UUID] = {}
        # The connection version is part of the key, so an edited proxy is tried at once.
        self._paused: dict[tuple[UUID, int], float] = {}

    def pause(self, proxy: Proxy) -> None:
        """Postpone a proxy that failed to carry a connection."""
        self._paused[proxy.id, proxy.connection_version] = self._clock() + self._cooldown

    def resume(self, proxy: Proxy) -> None:
        """Forget the failure of a proxy that works again."""
        self._paused.pop((proxy.id, proxy.connection_version), None)

    def order(self, route: Route) -> list[Proxy]:
        """Return all proxies in the order to try; failed and paused ones come last."""
        now = self._clock()
        self._paused = {key: until for key, until in self._paused.items() if until > now}
        reliable: list[Proxy] = []
        postponed: list[Proxy] = []
        for proxy in route.proxies:
            paused = (proxy.id, proxy.connection_version) in self._paused
            (postponed if paused or proxy.check.status == "failed" else reliable).append(proxy)

        if route.group.sticky:
            return self._keep_primary(route.group.id, reliable, postponed)
        self._primary.pop(route.group.id, None)

        turn = self._turns.get(route.group.id, 0)
        self._turns[route.group.id] = turn + 1
        result: list[Proxy] = []
        for proxies in (reliable, postponed):
            start = turn % len(proxies) if proxies else 0
            result += proxies[start:] + proxies[:start]
        return result

    def _keep_primary(
        self,
        group_id: UUID,
        reliable: list[Proxy],
        postponed: list[Proxy],
    ) -> list[Proxy]:
        """Put the primary proxy first; only a reliable proxy replaces an unreliable one."""
        primary = self._primary.get(group_id)
        if reliable and primary not in {proxy.id for proxy in reliable}:
            primary = self._primary[group_id] = reliable[0].id
        # Sorting is stable, so the other proxies keep their order.
        return sorted(reliable + postponed, key=lambda proxy: proxy.id != primary)
