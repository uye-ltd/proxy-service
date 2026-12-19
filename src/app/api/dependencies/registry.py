from typing import Annotated

from fastapi import Depends, HTTPException

from app.api.dependencies.container import get_container
from app.container import AppContainer
from app.infra.storage.base import StorageNotConfiguredError, StorageUnavailableError
from app.services.ports import ProxyChecker, UnitOfWork, UnitOfWorkFactory


async def get_unit_of_work_factory(
    container: Annotated[AppContainer, Depends(get_container)],
) -> UnitOfWorkFactory:
    """Return a factory of units of work, or fail with 503 without a database."""
    try:
        return await container.unit_of_work_factory()
    except (StorageNotConfiguredError, StorageUnavailableError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


RegistryFactory = Annotated[UnitOfWorkFactory, Depends(get_unit_of_work_factory)]


def get_unit_of_work(factory: RegistryFactory) -> UnitOfWork:
    """Return the unit of work of the current request."""
    return factory()


Registry = Annotated[UnitOfWork, Depends(get_unit_of_work)]


def get_checker(container: Annotated[AppContainer, Depends(get_container)]) -> ProxyChecker:
    """Return the proxy checker of the current application."""
    return container.checker


Checker = Annotated[ProxyChecker, Depends(get_checker)]
