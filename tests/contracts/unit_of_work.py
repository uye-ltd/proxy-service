from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from app.services.groups import DuplicateGroupError, DuplicatePortError
from app.services.models import (
    CheckResult,
    Details,
    Endpoint,
    Group,
    Proxy,
    ProxyFilter,
)
from app.services.ports import UnitOfWorkFactory
from app.services.proxies import DuplicateProxyError


def make_proxy(host: str = "proxy.test", **changes: object) -> Proxy:
    """Build a proxy with credentials."""
    proxy = Proxy(id=uuid4(), endpoint=Endpoint("http", host, 8080, "user", "s3cret"))
    return replace(proxy, **changes)  # type: ignore[arg-type]  # Tests pass valid fields.


def make_group(slug: str = "main", port: int | None = None) -> Group:
    """Build a group named after its slug."""
    return Group(id=uuid4(), slug=slug, name=slug.title(), port=port)


async def save(factory: UnitOfWorkFactory, *items: Proxy | Group) -> None:
    """Commit groups before the proxies that refer to them."""
    async with factory() as unit_of_work:
        for item in items:
            if isinstance(item, Group):
                await unit_of_work.groups.add(item)
        await unit_of_work.proxies.add([item for item in items if isinstance(item, Proxy)])
        await unit_of_work.commit()


async def load(factory: UnitOfWorkFactory, proxy: Proxy) -> Proxy | None:
    """Read a proxy in a new transaction."""
    async with factory() as unit_of_work:
        return await unit_of_work.proxies.get(proxy.id)


class UnitOfWorkContract:
    """Check behavior shared by the fake and PostgreSQL adapters."""

    async def test_proxy_round_trip_keeps_every_field(
        self, unit_of_work_factory: UnitOfWorkFactory
    ) -> None:
        group = make_group()
        details = Details("Name", "Comment", "DE", "Provider", date(2027, 1, 31))
        check = CheckResult("ok", datetime(2026, 12, 1, tzinfo=UTC), 120, "203.0.113.7")
        proxy = make_proxy(details=details, check=check, groups=(group,), enabled=False)

        await save(unit_of_work_factory, group, proxy)

        assert await load(unit_of_work_factory, proxy) == proxy

    async def test_uncommitted_changes_are_discarded(
        self, unit_of_work_factory: UnitOfWorkFactory
    ) -> None:
        proxy = make_proxy()
        async with unit_of_work_factory() as unit_of_work:
            await unit_of_work.proxies.add([proxy])
            assert await unit_of_work.proxies.get(proxy.id) == proxy

        assert await load(unit_of_work_factory, proxy) is None

    @pytest.mark.parametrize("username", ["user", None])
    async def test_same_identity_is_rejected(
        self, unit_of_work_factory: UnitOfWorkFactory, username: str | None
    ) -> None:
        endpoint = Endpoint("socks5", "proxy.test", 1080, username)
        await save(unit_of_work_factory, make_proxy(endpoint=endpoint))

        with pytest.raises(DuplicateProxyError):
            await save(unit_of_work_factory, make_proxy(endpoint=endpoint))

        async with unit_of_work_factory() as unit_of_work:
            assert await unit_of_work.proxies.identities() == {endpoint.identity}

    async def test_same_slug_is_rejected(self, unit_of_work_factory: UnitOfWorkFactory) -> None:
        await save(unit_of_work_factory, make_group())

        with pytest.raises(DuplicateGroupError):
            await save(unit_of_work_factory, make_group())

    async def test_same_port_is_rejected(self, unit_of_work_factory: UnitOfWorkFactory) -> None:
        other = make_group("other", 8081)
        await save(unit_of_work_factory, make_group("main", 8080), other, make_group("none"))
        await save(unit_of_work_factory, make_group("without-port"))

        with pytest.raises(DuplicatePortError):
            await save(unit_of_work_factory, make_group("third", 8080))
        with pytest.raises(DuplicatePortError):
            async with unit_of_work_factory() as unit_of_work:
                await unit_of_work.groups.update(replace(other, port=8080), ())

    async def test_update_replaces_fields_and_groups(
        self, unit_of_work_factory: UnitOfWorkFactory
    ) -> None:
        old, new = make_group("old"), make_group("new")
        proxy = make_proxy(groups=(old,))
        other = make_proxy("other.test")
        await save(unit_of_work_factory, old, new, proxy, other)

        updated = replace(proxy, endpoint=Endpoint("https", "new.test", 443), groups=(new,))
        async with unit_of_work_factory() as unit_of_work:
            assert await unit_of_work.proxies.get(proxy.id, for_update=True) == proxy
            await unit_of_work.proxies.update(updated)
            await unit_of_work.commit()
        assert await load(unit_of_work_factory, proxy) == updated

        async with unit_of_work_factory() as unit_of_work:
            with pytest.raises(DuplicateProxyError):
                await unit_of_work.proxies.update(replace(updated, endpoint=other.endpoint))

        async with unit_of_work_factory() as unit_of_work:
            await unit_of_work.proxies.update(make_proxy("absent.test"))
            assert len(await unit_of_work.proxies.find(ProxyFilter())) == 2

    async def test_find_applies_every_criterion(
        self, unit_of_work_factory: UnitOfWorkFactory
    ) -> None:
        group = make_group()
        first = make_proxy("a.test", details=Details(provider="100%_Fast"), groups=(group,))
        second = make_proxy("b.test", enabled=False, check=CheckResult(status="failed"))
        await save(unit_of_work_factory, group, second, first)

        cases = [
            (ProxyFilter(), [first, second]),
            (ProxyFilter(search="B.TEST"), [second]),
            (ProxyFilter(search="100%_f"), [first]),
            (ProxyFilter(search="%"), [first]),
            (ProxyFilter(search="\\"), []),
            (ProxyFilter(group_id=group.id), [first]),
            (ProxyFilter(status="failed"), [second]),
            (ProxyFilter(enabled=True), [first]),
        ]
        async with unit_of_work_factory() as unit_of_work:
            for criteria, expected in cases:
                assert await unit_of_work.proxies.find(criteria) == expected, criteria

    async def test_check_is_recorded_only_for_the_checked_endpoint(
        self, unit_of_work_factory: UnitOfWorkFactory
    ) -> None:
        proxy = make_proxy(connection_version=2)
        await save(unit_of_work_factory, proxy)
        result = CheckResult("failed", datetime(2026, 12, 1, tzinfo=UTC), error="timeout")

        async with unit_of_work_factory() as unit_of_work:
            assert not await unit_of_work.proxies.record_check(proxy.id, 1, result)
            assert not await unit_of_work.proxies.record_check(uuid4(), 2, result)
            assert await unit_of_work.proxies.record_check(proxy.id, 2, result)
            await unit_of_work.commit()

        assert await load(unit_of_work_factory, proxy) == replace(proxy, check=result)

    async def test_group_members_and_counts(self, unit_of_work_factory: UnitOfWorkFactory) -> None:
        group, empty = make_group("alpha"), make_group("beta")
        first, second = make_proxy("a.test"), make_proxy("b.test", enabled=False)
        await save(unit_of_work_factory, group, empty, first, second)
        renamed = replace(group, name="Aaa", port=8081)

        async with unit_of_work_factory() as unit_of_work:
            await unit_of_work.groups.update(renamed, {first.id, second.id, uuid4()})
            await unit_of_work.commit()

        async with unit_of_work_factory() as unit_of_work:
            summaries = await unit_of_work.groups.summaries()
            assert [(s.group, s.total, s.enabled) for s in summaries] == [
                (renamed, 2, 1),
                (empty, 0, 0),
            ]
            assert await unit_of_work.groups.get(group.id) == renamed
            assert await unit_of_work.groups.get_by_slug("alpha") == renamed
            assert await unit_of_work.groups.get_by_slug("absent") is None
            assert await unit_of_work.groups.get_many({group.id, uuid4()}) == (renamed,)

            await unit_of_work.groups.update(renamed, ())
            await unit_of_work.commit()

        assert await load(unit_of_work_factory, first) == first

    async def test_delete_keeps_the_other_side(
        self, unit_of_work_factory: UnitOfWorkFactory
    ) -> None:
        group, kept = make_group("gone"), make_group("kept")
        proxy = make_proxy(groups=(group, kept))
        await save(unit_of_work_factory, group, kept, proxy)

        async with unit_of_work_factory() as unit_of_work:
            assert await unit_of_work.groups.delete(group.id)
            assert not await unit_of_work.groups.delete(group.id)
            await unit_of_work.commit()
        assert await load(unit_of_work_factory, proxy) == replace(proxy, groups=(kept,))

        async with unit_of_work_factory() as unit_of_work:
            assert await unit_of_work.proxies.delete(proxy.id)
            assert not await unit_of_work.proxies.delete(proxy.id)
            await unit_of_work.commit()
        async with unit_of_work_factory() as unit_of_work:
            assert [s.total for s in await unit_of_work.groups.summaries()] == [0]
