from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.services import consumers
from app.services.consumers import (
    CONTAINER_LIFETIME,
    SAVE_INTERVAL,
    ConsumerDraft,
    ConsumerNotFoundError,
    DuplicateConsumerError,
    Sightings,
    consumer_name,
    create_consumer,
    delete_consumer,
    list_consumers,
    record_seen,
    update_consumer,
)
from app.services.errors import InvalidInputError
from app.services.groups import GroupNotFoundError
from tests.contracts.unit_of_work import make_group, save
from tests.fakes import FakeState, FakeUnitOfWork


@pytest.mark.parametrize(
    ("container", "expected"),
    [
        ("redis", "redis"),
        ("parser-api-2", "parser-api"),
        ("parser-api-run-16758203541a", "parser-api"),
        ("0123456789ab_parser-api-1", "parser-api"),
        ("0123456789ab_redis", "redis"),
        ("my-app-v2", "my-app-v2"),
        ("app-0123456789ab_x", "app-0123456789ab_x"),
        ("0123456789ab_", "0123456789ab_"),
        ("-1", "-1"),
    ],
)
def test_consumer_name(container: str, expected: str) -> None:
    assert consumer_name(container) == expected


async def test_consumer_lifecycle() -> None:
    state = FakeState()
    group = make_group()
    await save(lambda: FakeUnitOfWork(state), group)

    created = await create_consumer("parser-api", ConsumerDraft(group.id), FakeUnitOfWork(state))
    assert await list_consumers(FakeUnitOfWork(state)) == [created]

    updated = await update_consumer(
        created.id, ConsumerDraft(per_instance=True), FakeUnitOfWork(state)
    )
    assert (updated.group_id, updated.per_instance) == (None, True)
    assert await list_consumers(FakeUnitOfWork(state)) == [updated]

    await delete_consumer(created.id, FakeUnitOfWork(state))
    assert await list_consumers(FakeUnitOfWork(state)) == []


async def test_errors() -> None:
    state = FakeState()
    created = await create_consumer("app", ConsumerDraft(), FakeUnitOfWork(state))

    with pytest.raises(DuplicateConsumerError):
        await create_consumer("app", ConsumerDraft(), FakeUnitOfWork(state))
    with pytest.raises(InvalidInputError):
        await create_consumer("bad name", ConsumerDraft(), FakeUnitOfWork(state))
    with pytest.raises(GroupNotFoundError):
        await create_consumer("other", ConsumerDraft(uuid4()), FakeUnitOfWork(state))
    with pytest.raises(GroupNotFoundError):
        await update_consumer(created.id, ConsumerDraft(uuid4()), FakeUnitOfWork(state))
    with pytest.raises(ConsumerNotFoundError):
        await update_consumer(uuid4(), ConsumerDraft(), FakeUnitOfWork(state))
    with pytest.raises(ConsumerNotFoundError):
        await delete_consumer(uuid4(), FakeUnitOfWork(state))


async def test_record_seen_commits_only_when_there_is_something() -> None:
    state = FakeState()
    unit_of_work = FakeUnitOfWork(state)
    seen_at = datetime(2026, 12, 1, tzinfo=UTC)

    await record_seen({}, seen_at, unit_of_work)
    assert unit_of_work.commits == 0

    await record_seen({"app": ["app-1", "app-2"]}, seen_at, unit_of_work)
    assert unit_of_work.commits == 1
    [consumer] = await list_consumers(FakeUnitOfWork(state))
    assert (consumer.name, consumer.instances, consumer.last_seen_at) == (
        "app",
        ("app-1", "app-2"),
        seen_at,
    )


def test_sightings_are_stored_at_once_when_new_and_rarely_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    sightings = Sightings(clock=lambda: now)
    assert sightings.take() == {}

    sightings.note("api", "api-1")
    assert sightings.take() == {"api": ("api-1",)}
    sightings.note("api", "api-1")
    assert sightings.take() == {}
    now = SAVE_INTERVAL
    assert sightings.take() == {"api": ("api-1",)}

    sightings.note("api", "api-2")
    taken = sightings.take()
    assert taken == {"api": ("api-1", "api-2")}
    sightings.restore(taken)
    assert sightings.take() == taken

    monkeypatch.setattr(consumers, "MAX_CONTAINERS", 2)
    sightings.note("bot", "bot-1")
    assert sightings.take() == {}
    now += CONTAINER_LIFETIME
    sightings.note("api", "api-2")
    assert sightings.take() == {"api": ("api-2",)}
