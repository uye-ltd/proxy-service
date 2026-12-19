from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from typing import final
from uuid import UUID, uuid4

from app.services.errors import ConflictError, NotFoundError
from app.services.models import GATEWAY_PORTS, Group, GroupSummary
from app.services.ports import UnitOfWork


@final
class GroupNotFoundError(NotFoundError):
    """Identify a requested group that does not exist."""

    def __init__(self, group_id: UUID) -> None:
        self.group_id = group_id
        super().__init__(f"Group {group_id} was not found")


@final
class DuplicateGroupError(ConflictError):
    """Report a second group with the same slug."""

    def __init__(self) -> None:
        super().__init__("A group with this slug already exists")


@final
class DuplicatePortError(ConflictError):
    """Report a second group with the same gateway port."""

    def __init__(self) -> None:
        super().__init__("Another group already uses this gateway port")


@final
@dataclass(frozen=True, slots=True)
class GroupDraft:
    """Carry the editable attributes of a group."""

    name: str
    port: int | None = None
    sticky: bool = False


def next_free_port(groups: Iterable[Group]) -> int | None:
    """Suggest the lowest gateway port that no group uses."""
    used = {group.port for group in groups}
    return next((port for port in GATEWAY_PORTS if port not in used), None)


async def create_group(slug: str, draft: GroupDraft, unit_of_work: UnitOfWork) -> Group:
    """Create and commit an empty group; its slug never changes afterwards."""
    group = Group(id=uuid4(), slug=slug, name=draft.name, port=draft.port, sticky=draft.sticky)
    async with unit_of_work:
        await unit_of_work.groups.add(group)
        await unit_of_work.commit()
    return group


async def list_groups(unit_of_work: UnitOfWork) -> list[GroupSummary]:
    """List every group with its proxy counts."""
    async with unit_of_work:
        return await unit_of_work.groups.summaries()


async def get_group(group_id: UUID, unit_of_work: UnitOfWork) -> Group:
    """Retrieve a group or raise a service error when it is absent."""
    async with unit_of_work:
        group = await unit_of_work.groups.get(group_id)
    if group is None:
        raise GroupNotFoundError(group_id)
    return group


async def update_group(
    group_id: UUID,
    draft: GroupDraft,
    member_ids: Collection[UUID],
    unit_of_work: UnitOfWork,
) -> Group:
    """Replace the editable attributes and the members of a group."""
    async with unit_of_work:
        current = await unit_of_work.groups.get(group_id)
        if current is None:
            raise GroupNotFoundError(group_id)
        updated = replace(current, name=draft.name, port=draft.port, sticky=draft.sticky)
        await unit_of_work.groups.update(updated, member_ids)
        await unit_of_work.commit()
    return updated


async def delete_group(group_id: UUID, unit_of_work: UnitOfWork) -> None:
    """Delete a group and keep its proxies."""
    async with unit_of_work:
        if not await unit_of_work.groups.delete(group_id):
            raise GroupNotFoundError(group_id)
        await unit_of_work.commit()
