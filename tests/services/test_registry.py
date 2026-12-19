from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.services.errors import InvalidInputError
from app.services.groups import (
    GroupNotFoundError,
    create_group,
    delete_group,
    get_group,
    list_groups,
    list_served_proxies,
    next_free_port,
    update_group,
)
from app.services.models import GATEWAY_PORTS, CheckResult, Endpoint, ProxyFilter
from app.services.ports import UnitOfWorkFactory
from app.services.proxies import (
    ProxyDraft,
    ProxyNotFoundError,
    create_proxy,
    delete_proxy,
    find_proxies,
    get_proxy,
    set_proxy_enabled,
    update_proxy,
)
from tests.contracts.unit_of_work import UnitOfWorkContract, make_group, make_proxy, save
from tests.fakes import FakeState, FakeUnitOfWork


class TestFakeUnitOfWork(UnitOfWorkContract):
    @pytest.fixture
    def unit_of_work_factory(self) -> UnitOfWorkFactory:
        state = FakeState()
        return lambda: FakeUnitOfWork(state)


@pytest.fixture
def uow() -> FakeUnitOfWork:
    return FakeUnitOfWork()


async def test_create_and_read_proxy(uow: FakeUnitOfWork) -> None:
    group = await create_group("main", "Main", 8080, uow)
    draft = ProxyDraft(Endpoint("http", "a.test", 80), group_ids=frozenset({group.id}))

    proxy = await create_proxy(draft, uow)

    assert proxy.groups == (group,)
    assert proxy.check.status == "unknown"
    assert await get_proxy(proxy.id, uow) == proxy
    assert await find_proxies(ProxyFilter(), uow) == [proxy]


async def test_deleted_group_cannot_be_selected(uow: FakeUnitOfWork) -> None:
    draft = ProxyDraft(Endpoint("http", "a.test", 80), group_ids=frozenset({uuid4()}))

    with pytest.raises(InvalidInputError, match="no longer exists"):
        await create_proxy(draft, uow)

    assert uow.commits == 0


async def test_endpoint_change_discards_the_check(uow: FakeUnitOfWork) -> None:
    checked = CheckResult("ok", datetime(2026, 12, 1, tzinfo=UTC), 10, "203.0.113.7")
    proxy = make_proxy(check=checked)
    await save(lambda: uow, proxy)
    without_password = replace(proxy.endpoint, password=None)

    kept = await update_proxy(proxy.id, ProxyDraft(without_password), uow, keep_password=True)
    assert kept == proxy

    cleared = await update_proxy(proxy.id, ProxyDraft(without_password), uow, keep_password=False)
    assert cleared.endpoint.password is None
    assert cleared.check == CheckResult()
    assert cleared.connection_version == 2


async def test_kept_password_is_dropped_with_the_username(uow: FakeUnitOfWork) -> None:
    proxy = make_proxy()
    await save(lambda: uow, proxy)
    draft = ProxyDraft(Endpoint("http", "a.test", 80))

    updated = await update_proxy(proxy.id, draft, uow, keep_password=True)

    assert updated.endpoint.password is None


async def test_disabled_proxy_is_not_served_but_failed_is(uow: FakeUnitOfWork) -> None:
    group = await create_group("main", "Main", 8080, uow)
    failed = make_proxy("a.test", groups=(group,), check=CheckResult(status="failed"))
    disabled = make_proxy("b.test", groups=(group,))
    await save(lambda: uow, failed, disabled)

    await set_proxy_enabled(disabled.id, uow, enabled=False)

    assert await list_served_proxies("main", uow) == [failed]


async def test_group_lifecycle(uow: FakeUnitOfWork) -> None:
    proxy = make_proxy()
    await save(lambda: uow, proxy)
    group = await create_group("main", "Main", 8080, uow)

    updated = await update_group(group.id, "Renamed", 8081, [proxy.id], uow)

    assert await get_group(group.id, uow) == updated
    assert [(s.group.name, s.total) for s in await list_groups(uow)] == [("Renamed", 1)]
    await delete_group(group.id, uow)
    assert await get_proxy(proxy.id, uow) == proxy
    await delete_proxy(proxy.id, uow)
    assert await find_proxies(ProxyFilter(), uow) == []


def test_next_free_port_fills_gaps_and_ends() -> None:
    groups = [make_group(f"g{port}", port) for port in GATEWAY_PORTS]

    assert next_free_port([]) == 8080
    assert next_free_port([groups[0], groups[2], make_group()]) == 8081
    assert next_free_port(groups) is None


async def test_missing_items_raise_not_found(uow: FakeUnitOfWork) -> None:
    missing = uuid4()
    draft = ProxyDraft(Endpoint("http", "a.test", 80))

    with pytest.raises(ProxyNotFoundError) as error:
        await get_proxy(missing, uow)
    assert error.value.proxy_id == missing
    with pytest.raises(ProxyNotFoundError):
        await update_proxy(missing, draft, uow, keep_password=False)
    with pytest.raises(ProxyNotFoundError):
        await delete_proxy(missing, uow)
    with pytest.raises(GroupNotFoundError):
        await get_group(missing, uow)
    with pytest.raises(GroupNotFoundError):
        await update_group(missing, "Name", None, [], uow)
    with pytest.raises(GroupNotFoundError):
        await delete_group(missing, uow)
    with pytest.raises(GroupNotFoundError, match="absent"):
        await list_served_proxies("absent", uow)
