from typing import Annotated

from fastapi import Depends, HTTPException

from app.api.dependencies.container import get_container
from app.container import AppContainer
from app.infra.storage.base import (
    BackendSpec,
    StorageManager,
    StorageNotConfiguredError,
    StorageUnavailableError,
)


def get_storage(container: Annotated[AppContainer, Depends(get_container)]) -> StorageManager:
    """Return storage bound during the application lifespan."""
    return container.storage


Storage = Annotated[StorageManager, Depends(get_storage)]


async def acquire[T](storage: StorageManager, spec: BackendSpec[T]) -> T:
    """Return a backend client, or raise 503 if it is not configured or not reachable."""
    try:
        return await storage.get(spec)
    except (StorageNotConfiguredError, StorageUnavailableError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
