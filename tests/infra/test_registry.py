from typing import Final
from unittest.mock import MagicMock, create_autospec
from uuid import uuid4

import pytest
from prometheus_client import REGISTRY
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ClauseElement

from app.infra.crypto import PasswordCipher
from app.infra.storage.registry import (
    GroupRow,
    PostgresGroupRepository,
    PostgresProxyRepository,
    PostgresUnitOfWork,
    ProxyRow,
)
from app.services.errors import UnavailableError
from app.services.groups import DuplicateGroupError, DuplicatePortError
from app.services.models import CheckResult, Group, Proxy, ProxyFilter
from app.services.proxies import DuplicateProxyError
from tests.contracts.unit_of_work import make_group, make_proxy

# Behavior against a real database is covered by tests/integration/test_registry.py.

CIPHER: Final[PasswordCipher] = PasswordCipher("ab" * 32)


def make_session(*rows: object) -> MagicMock:
    """Create a mocked session whose queries return the given rows."""
    session: MagicMock = create_autospec(AsyncSession, instance=True)
    for method in (session.scalars, session.execute):
        result = MagicMock()
        result.all.return_value = list(rows)
        result.one_or_none.return_value = rows[0] if rows else None
        result.__iter__.side_effect = lambda: iter(rows)
        method.return_value = result
    session.scalar.return_value = rows[0] if rows else None
    return session


def group_row(group: Group) -> GroupRow:
    return GroupRow(id=group.id, slug=group.slug, name=group.name, port=group.port)


async def proxy_row(proxy: Proxy) -> ProxyRow:
    """Capture the row that the repository stores for a proxy."""
    session = make_session(*(group_row(group) for group in proxy.groups))
    await PostgresProxyRepository(session, CIPHER).add([proxy])
    row = session.add.call_args.args[0]
    assert isinstance(row, ProxyRow)
    return row


def sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))  # type: ignore[no-untyped-call]  # Untyped constructor.


def integrity_error(constraint: str) -> IntegrityError:
    return IntegrityError("INSERT", {}, Exception(f'violates "{constraint}"'))


async def test_stored_row_is_encrypted_and_maps_back() -> None:
    proxy = make_proxy(groups=(make_group(),), check=CheckResult(status="ok", latency_ms=5))

    row = await proxy_row(proxy)

    assert row.password_encrypted is not None
    assert "s3cret" not in row.password_encrypted
    repository = PostgresProxyRepository(make_session(row), CIPHER)
    assert await repository.get(proxy.id) == proxy
    assert await repository.get(proxy.id, for_update=True) == proxy
    assert await repository.find(ProxyFilter()) == [proxy]


async def test_find_builds_every_condition() -> None:
    session = make_session()
    criteria = ProxyFilter(search="a%", group_id=uuid4(), status="ok", enabled=True)

    assert await PostgresProxyRepository(session, CIPHER).find(criteria) == []

    query = sql(session.scalars.call_args.args[0])
    for fragment in ("ILIKE", "EXISTS", "proxies.status =", "proxies.enabled ="):
        assert fragment in query


async def test_identities_are_tuples() -> None:
    proxy = make_proxy()
    row = await proxy_row(proxy)

    identities = await PostgresProxyRepository(make_session(row), CIPHER).identities()

    assert identities == {proxy.endpoint.identity}


async def test_duplicate_identity_is_translated_and_other_errors_are_not() -> None:
    session = make_session()
    repository = PostgresProxyRepository(session, CIPHER)

    session.flush.side_effect = integrity_error("uq_proxies_identity")
    with pytest.raises(DuplicateProxyError):
        await repository.add([make_proxy()])

    session.flush.side_effect = integrity_error("proxy_group_members_group_id_fkey")
    with pytest.raises(IntegrityError):
        await repository.add([make_proxy()])


async def test_update_changes_the_loaded_row() -> None:
    proxy = make_proxy()
    row = await proxy_row(proxy)
    changed = make_proxy("changed.test", id=proxy.id, connection_version=2)
    session = make_session(row)
    session.scalars.side_effect = [session.scalars.return_value, []]

    await PostgresProxyRepository(session, CIPHER).update(changed)

    assert (row.host, row.connection_version) == ("changed.test", 2)
    session.flush.assert_awaited_once_with()

    absent = make_session()
    await PostgresProxyRepository(absent, CIPHER).update(changed)
    absent.flush.assert_not_awaited()


async def test_conditional_writes_report_whether_a_row_matched() -> None:
    proxy_id = uuid4()
    matched = PostgresProxyRepository(make_session(proxy_id), CIPHER)
    missed = PostgresProxyRepository(make_session(), CIPHER)

    assert await matched.record_check(proxy_id, 1, CheckResult())
    assert not await missed.record_check(proxy_id, 1, CheckResult())
    assert await matched.delete(proxy_id)
    assert not await missed.delete(proxy_id)
    assert await PostgresGroupRepository(make_session(proxy_id)).delete(proxy_id)
    assert not await PostgresGroupRepository(make_session()).delete(proxy_id)


async def test_group_queries_map_rows() -> None:
    group = make_group()
    session = make_session(group_row(group))
    session.get.return_value = group_row(group)
    repository = PostgresGroupRepository(session)

    assert await repository.get(group.id) == group
    assert await repository.get_by_slug(group.slug) == group
    assert await repository.get_many({group.id}) == (group,)

    session.execute.return_value.all.return_value = [(group_row(group), 3, 2)]
    [summary] = await repository.summaries()
    assert (summary.group, summary.total, summary.enabled) == (group, 3, 2)


async def test_group_writes() -> None:
    group = make_group()
    session = make_session()
    repository = PostgresGroupRepository(session)

    await repository.add(group)
    session.flush.side_effect = integrity_error("proxy_groups_slug_key")
    with pytest.raises(DuplicateGroupError):
        await repository.add(group)

    await repository.update(group, ())
    assert session.execute.await_count == 2

    session.execute.side_effect = integrity_error("proxy_groups_port_key")
    with pytest.raises(DuplicatePortError):
        await repository.update(group, ())

    proxy_id = uuid4()
    with_member = make_session(proxy_id)
    await PostgresGroupRepository(with_member).update(group, {proxy_id})
    assert with_member.execute.call_args.args[1] == [{"proxy_id": proxy_id, "group_id": group.id}]


async def test_lost_connection_is_reported_as_unavailable() -> None:
    session = make_session()
    session.get.side_effect = OperationalError("SELECT", {}, Exception("connection refused"))

    with pytest.raises(UnavailableError):
        async with PostgresUnitOfWork(MagicMock(return_value=session), CIPHER) as unit_of_work:
            await unit_of_work.groups.get(uuid4())

    session.close.assert_awaited_once_with()


async def test_unit_of_work_owns_one_session_at_a_time() -> None:
    session = make_session()
    factory = MagicMock(return_value=session)
    unit_of_work = PostgresUnitOfWork(factory, CIPHER)
    labels = {"backend": "postgres_orm", "operation": "commit", "result": "ok"}
    before = REGISTRY.get_sample_value("app_database_operations_total", labels) or 0

    with pytest.raises(RuntimeError, match="not active"):
        await unit_of_work.commit()

    async with unit_of_work:
        with pytest.raises(RuntimeError, match="already active"):
            await unit_of_work.__aenter__()
        await unit_of_work.commit()

    session.commit.assert_awaited_once_with()
    session.close.assert_awaited_once_with()
    assert REGISTRY.get_sample_value("app_database_operations_total", labels) == before + 1
