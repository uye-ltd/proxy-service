from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from app.services.models import (
    CheckResult,
    Consumer,
    Endpoint,
    Group,
    GroupSummary,
    Identity,
    Proxy,
    ProxyFilter,
)


class ProxyRepository(Protocol):
    """Store and retrieve proxies within a unit of work."""

    async def add(self, proxies: Iterable[Proxy]) -> None:
        """Stage new proxies, or raise `DuplicateProxyError`."""
        ...

    async def get(self, proxy_id: UUID, *, for_update: bool = False) -> Proxy | None:
        """Find a proxy, optionally locking it until the transaction ends."""
        ...

    async def find(self, criteria: ProxyFilter) -> list[Proxy]:
        """List matching proxies ordered by host, port and user name."""
        ...

    async def identities(self) -> set[Identity]:
        """Return the identity of every stored proxy."""
        ...

    async def update(self, proxy: Proxy) -> None:
        """Replace a stored proxy, or raise `DuplicateProxyError`."""
        ...

    async def record_check(
        self,
        proxy_id: UUID,
        connection_version: int,
        result: CheckResult,
    ) -> bool:
        """Save a check result unless the endpoint has changed since the check started."""
        ...

    async def delete(self, proxy_id: UUID) -> bool:
        """Remove a proxy and report whether it existed."""
        ...


class GroupRepository(Protocol):
    """Store and retrieve groups within a unit of work."""

    async def add(self, group: Group) -> None:
        """Stage a new group, or raise `DuplicateGroupError` or `DuplicatePortError`."""
        ...

    async def get(self, group_id: UUID) -> Group | None:
        """Find a group by ID."""
        ...

    async def get_many(self, group_ids: Collection[UUID]) -> tuple[Group, ...]:
        """Return the existing groups among the given IDs, ordered by name."""
        ...

    async def summaries(self) -> list[GroupSummary]:
        """List every group with its proxy counts, ordered by name."""
        ...

    async def update(self, group: Group, member_ids: Collection[UUID]) -> None:
        """Replace everything but the slug, and the members, or raise `DuplicatePortError`.

        Unknown proxy IDs are ignored.
        """
        ...

    async def delete(self, group_id: UUID) -> bool:
        """Remove a group, keep its proxies, and report whether it existed."""
        ...


class ConsumerRepository(Protocol):
    """Store and retrieve consumers within a unit of work."""

    async def add(self, consumer: Consumer) -> None:
        """Stage a new consumer, or raise `DuplicateConsumerError` or `GroupNotFoundError`."""
        ...

    async def get(self, consumer_id: UUID) -> Consumer | None:
        """Find a consumer by ID."""
        ...

    async def find_all(self) -> list[Consumer]:
        """List every consumer ordered by name."""
        ...

    async def update(self, consumer: Consumer) -> None:
        """Replace the group and the per-instance flag, or raise `GroupNotFoundError`."""
        ...

    async def record_seen(self, seen: Mapping[str, Collection[str]], seen_at: datetime) -> None:
        """Upsert the containers seen per consumer name in one statement.

        Unknown consumers are created without a group; known ones keep their group and flag.
        """
        ...

    async def delete(self, consumer_id: UUID) -> bool:
        """Remove a consumer and report whether it existed."""
        ...


class UnitOfWork(Protocol):
    """Manage a transaction whose changes require an explicit commit."""

    @property
    def proxies(self) -> ProxyRepository:
        """Expose the proxy repository bound to this transaction."""
        ...

    @property
    def groups(self) -> GroupRepository:
        """Expose the group repository bound to this transaction."""
        ...

    @property
    def consumers(self) -> ConsumerRepository:
        """Expose the consumer repository bound to this transaction."""
        ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None:
        """Persist changes made in this unit of work."""
        ...


class ProxyChecker(Protocol):
    """Test whether a proxy can carry requests."""

    async def check(self, endpoint: Endpoint) -> CheckResult:
        """Return the outcome; an unusable proxy is a result, not an exception."""
        ...


type UnitOfWorkFactory = Callable[[], UnitOfWork]
