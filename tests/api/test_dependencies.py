from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api.dependencies.storage import acquire
from app.infra.storage.base import POSTGRES_ORM, StorageHandle, StorageManager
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
