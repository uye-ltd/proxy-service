from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import final
from uuid import UUID, uuid4

from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from app.services.models import CheckResult, Details, Endpoint, Group, Proxy, ProxyFilter
from app.services.ports import UnitOfWork


@final
class ProxyNotFoundError(NotFoundError):
    """Identify a proxy requested by ID that does not exist."""

    def __init__(self, proxy_id: UUID) -> None:
        self.proxy_id = proxy_id
        super().__init__(f"Proxy {proxy_id} was not found")


@final
class DuplicateProxyError(ConflictError):
    """Report a second proxy with the same scheme, host, port and user name."""

    def __init__(self) -> None:
        super().__init__("A proxy with this scheme, host, port and username already exists")


@final
@dataclass(frozen=True, slots=True)
class ProxyDraft:
    """Hold the editable attributes of a proxy."""

    endpoint: Endpoint
    details: Details = field(default_factory=Details)
    enabled: bool = True
    group_ids: frozenset[UUID] = frozenset()


async def resolve_groups(
    group_ids: Collection[UUID],
    unit_of_work: UnitOfWork,
) -> tuple[Group, ...]:
    """Load the selected groups or reject a selection that contains a deleted one."""
    groups = await unit_of_work.groups.get_many(group_ids)
    if len(groups) != len(set(group_ids)):
        raise InvalidInputError("A selected group no longer exists")
    return groups


async def require_proxy(
    proxy_id: UUID,
    unit_of_work: UnitOfWork,
    *,
    for_update: bool = False,
) -> Proxy:
    """Load a proxy inside an active unit of work or raise a service error."""
    proxy = await unit_of_work.proxies.get(proxy_id, for_update=for_update)
    if proxy is None:
        raise ProxyNotFoundError(proxy_id)
    return proxy


async def create_proxy(draft: ProxyDraft, unit_of_work: UnitOfWork) -> Proxy:
    """Create and commit a proxy."""
    async with unit_of_work:
        proxy = Proxy(
            id=uuid4(),
            endpoint=draft.endpoint,
            details=draft.details,
            enabled=draft.enabled,
            groups=await resolve_groups(draft.group_ids, unit_of_work),
        )
        await unit_of_work.proxies.add([proxy])
        await unit_of_work.commit()
    return proxy


async def get_proxy(proxy_id: UUID, unit_of_work: UnitOfWork) -> Proxy:
    """Retrieve a proxy or raise a service error when it is absent."""
    async with unit_of_work:
        return await require_proxy(proxy_id, unit_of_work)


async def find_proxies(criteria: ProxyFilter, unit_of_work: UnitOfWork) -> list[Proxy]:
    """List proxies that match the criteria."""
    async with unit_of_work:
        return await unit_of_work.proxies.find(criteria)


async def update_proxy(
    proxy_id: UUID,
    draft: ProxyDraft,
    unit_of_work: UnitOfWork,
    *,
    keep_password: bool,
) -> Proxy:
    """Replace a proxy; a changed endpoint discards the previous check result."""
    async with unit_of_work:
        current = await require_proxy(proxy_id, unit_of_work, for_update=True)

        endpoint = draft.endpoint
        if keep_password and endpoint.username is not None:
            endpoint = replace(endpoint, password=current.endpoint.password)
        changed = endpoint != current.endpoint

        updated = replace(
            current,
            endpoint=endpoint,
            details=draft.details,
            enabled=draft.enabled,
            groups=await resolve_groups(draft.group_ids, unit_of_work),
            check=CheckResult() if changed else current.check,
            connection_version=current.connection_version + changed,
        )
        await unit_of_work.proxies.update(updated)
        await unit_of_work.commit()
    return updated


async def set_proxy_enabled(proxy_id: UUID, unit_of_work: UnitOfWork, *, enabled: bool) -> Proxy:
    """Include a proxy in or exclude it from the lists served to consumers."""
    async with unit_of_work:
        current = await require_proxy(proxy_id, unit_of_work, for_update=True)
        updated = replace(current, enabled=enabled)
        await unit_of_work.proxies.update(updated)
        await unit_of_work.commit()
    return updated


async def delete_proxy(proxy_id: UUID, unit_of_work: UnitOfWork) -> None:
    """Delete a proxy and its group memberships."""
    async with unit_of_work:
        if not await unit_of_work.proxies.delete(proxy_id):
            raise ProxyNotFoundError(proxy_id)
        await unit_of_work.commit()
