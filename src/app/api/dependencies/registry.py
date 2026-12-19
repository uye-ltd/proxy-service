from typing import Annotated

from fastapi import Depends

from app.api.dependencies.container import get_container
from app.api.dependencies.storage import acquire
from app.container import AppContainer
from app.infra.storage.base import POSTGRES_ORM
from app.services.ports import UnitOfWork


async def get_unit_of_work(
    container: Annotated[AppContainer, Depends(get_container)],
) -> UnitOfWork:
    """Return a unit of work backed by PostgreSQL, or fail with 503 without a database."""
    sessions = await acquire(container.storage, POSTGRES_ORM)
    if container.cipher is None:
        raise RuntimeError("Password cipher is not initialized")
    from app.infra.storage.registry import PostgresUnitOfWork  # noqa: PLC0415 - optional extra

    return PostgresUnitOfWork(sessions, container.cipher)


Registry = Annotated[UnitOfWork, Depends(get_unit_of_work)]
