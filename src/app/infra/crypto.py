from base64 import urlsafe_b64encode
from typing import final

from cryptography.fernet import Fernet, InvalidToken


@final
class PasswordDecryptionError(RuntimeError):
    """Report a stored password that the configured key cannot decrypt."""

    def __init__(self) -> None:
        super().__init__("A stored password cannot be decrypted; check APP_ENCRYPTION_KEY")


@final
class PasswordCipher:
    """Encrypt proxy passwords with a 32-byte key given as 64 hexadecimal characters."""

    def __init__(self, key: str) -> None:
        self._fernet = Fernet(urlsafe_b64encode(bytes.fromhex(key)))

    def encrypt(self, password: str) -> str:
        """Return an authenticated ciphertext of the password."""
        return self._fernet.encrypt(password.encode()).decode()

    def decrypt(self, token: str) -> str:
        """Return the password stored in a ciphertext."""
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise PasswordDecryptionError from exc
