from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api.dependencies.registry import get_unit_of_work, get_unit_of_work_factory
from app.config import Settings
from app.container import AppContainer
from app.infra.crypto import PasswordCipher
from app.infra.storage.base import StorageHandle, StorageManager
from app.infra.storage.registry import PostgresUnitOfWork
from tests.fakes import FakeChecker, make_handle


def make_container(handle: StorageHandle | None, cipher: PasswordCipher | None) -> AppContainer:
    storage = StorageManager()
    if handle is not None:
        storage.handles["postgres_orm"] = handle
    return AppContainer(Settings(environment="test"), storage, FakeChecker(), cipher)


async def test_unit_of_work_uses_the_configured_database() -> None:
    container = make_container(make_handle(MagicMock()), PasswordCipher("ab" * 32))

    factory = await get_unit_of_work_factory(container)

    assert isinstance(get_unit_of_work(factory), PostgresUnitOfWork)


async def test_missing_cipher_is_a_programming_error() -> None:
    with pytest.raises(RuntimeError, match="cipher"):
        await get_unit_of_work_factory(make_container(make_handle(MagicMock()), None))


async def test_missing_or_unreachable_database_returns_503() -> None:
    down = AsyncMock(side_effect=ConnectionError("down"))
    unreachable = StorageHandle(acquire=down, check=AsyncMock(), close=AsyncMock())

    for handle, detail in [
        (None, "postgres_orm is not configured"),
        (unreachable, "postgres_orm is unavailable"),
    ]:
        with pytest.raises(HTTPException) as error:
            await get_unit_of_work_factory(make_container(handle, None))
        assert error.value.status_code == 503
        assert error.value.detail == detail
