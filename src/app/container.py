from dataclasses import dataclass
from typing import final

from app.config import Settings
from app.infra.crypto import PasswordCipher
from app.infra.storage.base import POSTGRES_ORM, StorageManager
from app.services.ports import ProxyChecker, UnitOfWork, UnitOfWorkFactory


@final
@dataclass(frozen=True)
class AppContainer:
    """Hold the settings and adapters owned by one application."""

    settings: Settings
    storage: StorageManager
    checker: ProxyChecker
    cipher: PasswordCipher | None = None

    async def unit_of_work_factory(self) -> UnitOfWorkFactory:
        """Return a factory of PostgreSQL units of work, or raise a storage error."""
        sessions = await self.storage.get(POSTGRES_ORM)
        cipher = self.cipher
        if cipher is None:
            raise RuntimeError("Password cipher is not initialized")
        from app.infra.storage.registry import PostgresUnitOfWork  # noqa: PLC0415 - optional extra

        def create() -> UnitOfWork:
            return PostgresUnitOfWork(sessions, cipher)

        return create
