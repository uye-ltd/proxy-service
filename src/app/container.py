from dataclasses import dataclass
from typing import final

from app.config import Settings
from app.infra.crypto import PasswordCipher
from app.infra.storage.base import StorageManager


@final
@dataclass(frozen=True)
class AppContainer:
    """Hold the settings, storage manager and password cipher owned by one application."""

    settings: Settings
    storage: StorageManager
    cipher: PasswordCipher | None = None
