from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.infra.crypto import PasswordCipher
from app.infra.storage.registry import PostgresUnitOfWork
from app.services.ports import UnitOfWorkFactory
from tests.contracts.unit_of_work import UnitOfWorkContract, make_proxy, save

pytestmark = pytest.mark.enable_socket


@pytest.fixture
async def engine(postgres_dsn: str) -> AsyncIterator[AsyncEngine]:
    """Connect to the migrated database and empty its tables."""
    engine = create_async_engine(postgres_dsn)
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE proxies, proxy_groups, consumers CASCADE"))
    yield engine
    await engine.dispose()


@pytest.fixture
def unit_of_work_factory(engine: AsyncEngine) -> UnitOfWorkFactory:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    cipher = PasswordCipher("ab" * 32)
    return lambda: PostgresUnitOfWork(sessions, cipher)


class TestPostgresUnitOfWork(UnitOfWorkContract):
    pass


async def test_password_is_stored_encrypted(
    engine: AsyncEngine, unit_of_work_factory: UnitOfWorkFactory
) -> None:
    await save(unit_of_work_factory, make_proxy())

    async with engine.connect() as connection:
        row = (await connection.execute(text("SELECT proxies::text FROM proxies"))).scalar_one()

    assert "s3cret" not in row
