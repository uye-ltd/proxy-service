from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api.dependencies.registry import get_unit_of_work
from app.api.dependencies.storage import acquire
from app.config import Settings
from app.container import AppContainer
from app.infra.crypto import PasswordCipher
from app.infra.storage.base import POSTGRES_ORM, StorageHandle, StorageManager
from app.infra.storage.registry import PostgresUnitOfWork
from tests.fakes import make_handle


async def test_unconfigured_storage_returns_503() -> None:
    with pytest.raises(HTTPException) as error:
        await acquire(StorageManager(), POSTGRES_ORM)

    assert error.value.status_code == 503
    assert error.value.detail == "postgres_orm is not configured"


async def test_configured_storage_returns_client() -> None:
    manager = StorageManager()
    client = object()
    manager.handles["postgres_orm"] = make_handle(client)

    assert await acquire(manager, POSTGRES_ORM) is client


async def test_unreachable_backend_returns_503() -> None:
    manager = StorageManager()
    manager.handles["postgres_orm"] = StorageHandle(
        acquire=AsyncMock(side_effect=ConnectionError("down")),
        check=AsyncMock(),
        close=AsyncMock(),
    )

    with pytest.raises(HTTPException) as error:
        await acquire(manager, POSTGRES_ORM)

    assert error.value.status_code == 503


async def test_unit_of_work_uses_the_configured_database() -> None:
    storage = StorageManager()
    storage.handles["postgres_orm"] = make_handle(MagicMock())
    settings = Settings(environment="test")
    container = AppContainer(settings, storage, PasswordCipher("ab" * 32))

    assert isinstance(await get_unit_of_work(container), PostgresUnitOfWork)
    with pytest.raises(RuntimeError, match="cipher"):
        await get_unit_of_work(AppContainer(settings, storage))
