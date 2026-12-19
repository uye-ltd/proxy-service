import pytest

from app.infra.crypto import PasswordCipher, PasswordDecryptionError


def test_round_trip_hides_the_password() -> None:
    cipher = PasswordCipher("ab" * 32)

    token = cipher.encrypt("pässword")

    assert "pässword" not in token
    assert cipher.decrypt(token) == "pässword"


def test_another_key_cannot_decrypt() -> None:
    token = PasswordCipher("ab" * 32).encrypt("password")

    with pytest.raises(PasswordDecryptionError, match="APP_ENCRYPTION_KEY"):
        PasswordCipher("cd" * 32).decrypt(token)
