import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, final
from uuid import UUID, uuid4

from app.services.errors import ConflictError, NotFoundError
from app.services.groups import GroupNotFoundError
from app.services.models import Consumer
from app.services.ports import UnitOfWork

RECREATION_PREFIX: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{12}_")
INSTANCE_SUFFIX: Final[re.Pattern[str]] = re.compile(r"(?:-run-[0-9a-f]+|-\d+)$")

# A container that has not connected for this long is no longer listed.
CONTAINER_LIFETIME: Final[float] = 3600.0
# New containers are stored at once; the time of the last connection only this often.
SAVE_INTERVAL: Final[float] = 60.0
MAX_CONTAINERS: Final[int] = 1000


@final
class ConsumerNotFoundError(NotFoundError):
    """Identify a requested consumer that does not exist."""

    def __init__(self, consumer_id: UUID) -> None:
        self.consumer_id = consumer_id
        super().__init__(f"Consumer {consumer_id} was not found")


@final
class DuplicateConsumerError(ConflictError):
    """Report a second consumer with the same name."""

    def __init__(self) -> None:
        super().__init__("A consumer with this name already exists")


@final
@dataclass(frozen=True, slots=True)
class ConsumerDraft:
    """Carry the editable attributes of a consumer."""

    group_id: UUID | None = None
    per_instance: bool = False


def consumer_name(container: str) -> str:
    """Derive the application name from a Compose container name."""
    name = RECREATION_PREFIX.sub("", container, count=1)
    return INSTANCE_SUFFIX.sub("", name, count=1) or name or container


async def _require_group(group_id: UUID | None, unit_of_work: UnitOfWork) -> None:
    if group_id is not None and await unit_of_work.groups.get(group_id) is None:
        raise GroupNotFoundError(group_id)


async def create_consumer(name: str, draft: ConsumerDraft, unit_of_work: UnitOfWork) -> Consumer:
    """Create and commit a consumer; its name never changes afterwards."""
    consumer = Consumer(
        id=uuid4(),
        name=name,
        group_id=draft.group_id,
        per_instance=draft.per_instance,
    )
    async with unit_of_work:
        await _require_group(draft.group_id, unit_of_work)
        await unit_of_work.consumers.add(consumer)
        await unit_of_work.commit()
    return consumer


async def list_consumers(unit_of_work: UnitOfWork) -> list[Consumer]:
    """List every consumer ordered by name."""
    async with unit_of_work:
        return await unit_of_work.consumers.find_all()


async def update_consumer(
    consumer_id: UUID,
    draft: ConsumerDraft,
    unit_of_work: UnitOfWork,
) -> Consumer:
    """Replace the group and the per-instance flag of a consumer."""
    async with unit_of_work:
        current = await unit_of_work.consumers.get(consumer_id)
        if current is None:
            raise ConsumerNotFoundError(consumer_id)
        await _require_group(draft.group_id, unit_of_work)
        updated = replace(current, group_id=draft.group_id, per_instance=draft.per_instance)
        await unit_of_work.consumers.update(updated)
        await unit_of_work.commit()
    return updated


async def delete_consumer(consumer_id: UUID, unit_of_work: UnitOfWork) -> None:
    """Delete a consumer; it is created again when its containers are seen."""
    async with unit_of_work:
        if not await unit_of_work.consumers.delete(consumer_id):
            raise ConsumerNotFoundError(consumer_id)
        await unit_of_work.commit()


async def record_seen(
    seen: Mapping[str, Collection[str]],
    seen_at: datetime,
    unit_of_work: UnitOfWork,
) -> None:
    """Store the containers currently known per consumer name."""
    if not seen:
        return
    async with unit_of_work:
        await unit_of_work.consumers.record_seen(seen, seen_at)
        await unit_of_work.commit()


@final
class Sightings:
    """Collect the containers that connect until they are stored."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        # The time of the latest connection of every container, by consumer name.
        self._containers: dict[str, dict[str, float]] = {}
        self._pending: set[str] = set()
        self._urgent = False
        self._save_at = clock()

    def note(self, consumer: str, container: str) -> None:
        """Remember a connection; new containers beyond the limit are ignored."""
        if container not in self._containers.get(consumer, {}):
            if sum(map(len, self._containers.values())) >= MAX_CONTAINERS:
                return
            self._urgent = True
        self._containers.setdefault(consumer, {})[container] = self._clock()
        self._pending.add(consumer)

    def take(self) -> dict[str, tuple[str, ...]]:
        """Return the containers of changed consumers when it is time to store them."""
        now = self._clock()
        self._forget(now - CONTAINER_LIFETIME)
        if not self._pending or not (self._urgent or now >= self._save_at):
            return {}
        taken = {name: tuple(self._containers[name]) for name in self._pending}
        self._pending.clear()
        self._urgent = False
        self._save_at = now + SAVE_INTERVAL
        return taken

    def restore(self, consumers: Iterable[str]) -> None:
        """Keep consumers that could not be stored for the next attempt."""
        self._pending.update(consumers)
        self._urgent = True

    def _forget(self, before: float) -> None:
        current = {
            name: {container: seen for container, seen in containers.items() if seen > before}
            for name, containers in self._containers.items()
        }
        self._containers = {name: containers for name, containers in current.items() if containers}
        self._pending &= self._containers.keys()
