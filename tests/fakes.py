from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import TracebackType
from typing import Self
from unittest.mock import AsyncMock
from uuid import UUID

from app.infra.storage.base import StorageHandle
from app.services.groups import DuplicateGroupError, DuplicatePortError
from app.services.models import (
    CheckResult,
    Endpoint,
    Group,
    GroupSummary,
    Identity,
    Proxy,
    ProxyFilter,
)
from app.services.proxies import DuplicateProxyError


@dataclass
class FakeState:
    """Hold committed or staged rows."""

    proxies: dict[UUID, Proxy] = field(default_factory=dict)
    groups: dict[UUID, Group] = field(default_factory=dict)

    def copy(self) -> FakeState:
        return FakeState(dict(self.proxies), dict(self.groups))


def matches(proxy: Proxy, criteria: ProxyFilter) -> bool:
    """Apply a filter the way the PostgreSQL adapter does."""
    details = proxy.details
    texts = (
        proxy.endpoint.host,
        proxy.endpoint.username,
        details.name,
        details.comment,
        details.country,
        details.provider,
        proxy.check.external_ip,
    )
    search = (criteria.search or "").lower()
    return (
        any(search in text.lower() for text in texts if text is not None)
        and (criteria.group_id is None or criteria.group_id in {g.id for g in proxy.groups})
        and criteria.status in (None, proxy.check.status)
        and criteria.enabled in (None, proxy.enabled)
    )


class FakeProxies:
    """Mirror `PostgresProxyRepository` in memory."""

    def __init__(self, state: FakeState) -> None:
        self._state = state

    def _store(self, proxy: Proxy) -> None:
        for other in self._state.proxies.values():
            if other.id != proxy.id and other.endpoint.identity == proxy.endpoint.identity:
                raise DuplicateProxyError
        self._state.proxies[proxy.id] = proxy

    async def add(self, proxies: Iterable[Proxy]) -> None:
        for proxy in proxies:
            self._store(proxy)

    async def get(self, proxy_id: UUID, *, for_update: bool = False) -> Proxy | None:
        return self._state.proxies.get(proxy_id)

    async def find(self, criteria: ProxyFilter) -> list[Proxy]:
        found = [p for p in self._state.proxies.values() if matches(p, criteria)]
        return sorted(
            found,
            key=lambda p: (p.endpoint.host, p.endpoint.port, p.endpoint.username or "~"),
        )

    async def identities(self) -> set[Identity]:
        return {proxy.endpoint.identity for proxy in self._state.proxies.values()}

    async def update(self, proxy: Proxy) -> None:
        if proxy.id in self._state.proxies:
            self._store(proxy)

    async def record_check(
        self,
        proxy_id: UUID,
        connection_version: int,
        result: CheckResult,
    ) -> bool:
        proxy = self._state.proxies.get(proxy_id)
        if proxy is None or proxy.connection_version != connection_version:
            return False
        self._state.proxies[proxy_id] = replace(proxy, check=result)
        return True

    async def delete(self, proxy_id: UUID) -> bool:
        return self._state.proxies.pop(proxy_id, None) is not None


class FakeGroups:
    """Mirror `PostgresGroupRepository` in memory."""

    def __init__(self, state: FakeState) -> None:
        self._state = state

    def _store(self, group: Group) -> None:
        for other in self._state.groups.values():
            if other.id != group.id and group.port is not None and other.port == group.port:
                raise DuplicatePortError
        self._state.groups[group.id] = group

    async def add(self, group: Group) -> None:
        if await self.get_by_slug(group.slug) is not None:
            raise DuplicateGroupError
        self._store(group)

    async def get(self, group_id: UUID) -> Group | None:
        return self._state.groups.get(group_id)

    async def get_by_slug(self, slug: str) -> Group | None:
        return next((g for g in self._state.groups.values() if g.slug == slug), None)

    async def get_many(self, group_ids: Collection[UUID]) -> tuple[Group, ...]:
        found = [group for group in self._state.groups.values() if group.id in group_ids]
        return tuple(sorted(found, key=lambda group: group.name))

    async def summaries(self) -> list[GroupSummary]:
        result = []
        for group in sorted(self._state.groups.values(), key=lambda g: (g.name, g.slug)):
            members = [p for p in self._state.proxies.values() if group in p.groups]
            result.append(GroupSummary(group, len(members), sum(p.enabled for p in members)))
        return result

    def _replace_membership(self, group: Group, members: Collection[UUID]) -> None:
        for proxy in list(self._state.proxies.values()):
            groups = [g for g in proxy.groups if g.id != group.id]
            if proxy.id in members:
                groups.append(group)
            ordered = tuple(sorted(groups, key=lambda g: g.name))
            self._state.proxies[proxy.id] = replace(proxy, groups=ordered)

    async def update(self, group: Group, member_ids: Collection[UUID]) -> None:
        self._store(group)
        self._replace_membership(group, member_ids)

    async def delete(self, group_id: UUID) -> bool:
        group = self._state.groups.pop(group_id, None)
        if group is None:
            return False
        self._replace_membership(group, ())
        return True


class FakeUnitOfWork:
    """Mirror `PostgresUnitOfWork`: uncommitted changes are dropped on exit."""

    proxies: FakeProxies
    groups: FakeGroups

    def __init__(self, state: FakeState | None = None) -> None:
        self.state = state if state is not None else FakeState()
        self.commits = 0

    async def __aenter__(self) -> Self:
        self._staged = self.state.copy()
        self.proxies = FakeProxies(self._staged)
        self.groups = FakeGroups(self._staged)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del self._staged

    async def commit(self) -> None:
        staged = self._staged.copy()
        self.state.proxies, self.state.groups = staged.proxies, staged.groups
        self.commits += 1


class FakeChecker:
    """Return a fixed result and record the checked endpoints."""

    def __init__(self, result: CheckResult | None = None) -> None:
        self.result = result or CheckResult(
            "ok", datetime(2026, 12, 1, tzinfo=UTC), 42, "203.0.113.7"
        )
        self.checked: list[Endpoint] = []

    async def check(self, endpoint: Endpoint) -> CheckResult:
        self.checked.append(endpoint)
        return self.result


def make_handle(
    client: object,
    check: Callable[[], Awaitable[None]] | None = None,
    close: Callable[[], Awaitable[None]] | None = None,
) -> StorageHandle:
    """Wrap a fake client in a handle whose lifecycle calls are mocks by default."""
    return StorageHandle.of(client, check=check or AsyncMock(), close=close or AsyncMock())
