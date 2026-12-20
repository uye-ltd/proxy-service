import os
import re
from pathlib import Path
from typing import Annotated, Final

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.api.dependencies.config import get_config
from app.api.dependencies.storage import get_storage
from app.config import PostgresOrmSettings, Settings, load_settings
from app.config.settings import env_fields
from app.infra.storage.base import StorageManager
from app.main import create_app

ENV_EXAMPLE: Final[Path] = Path(__file__).parents[2] / ".env.example"


def add_probe(application: FastAPI) -> None:
    """Add a route that exposes the application's bound settings and storage identity."""

    @application.get("/_probe")
    def probe(
        config: Annotated[Settings, Depends(get_config)],
        storage: Annotated[StorageManager, Depends(get_storage)],
    ) -> dict[str, str]:
        return {"name": config.name, "storage": str(id(storage))}


def test_settings_use_code_defaults_and_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = load_settings()
    assert defaults.name == "Proxy Service"
    assert defaults.log_level == "INFO"
    assert defaults.postgres_orm is None
    assert defaults.allowed_hosts == ["localhost", "127.0.0.1"]

    monkeypatch.setenv("APP_NAME", "From environment")
    monkeypatch.setenv("APP_POSTGRES_ORM__DSN", "postgresql+psycopg://user:hunter2@db/app")
    monkeypatch.setenv("APP_POSTGRES_ORM__POOL_SIZE", "3")
    configured = load_settings()

    assert configured.name == "From environment"
    assert configured.postgres_orm is not None
    assert configured.postgres_orm.pool_size == 3
    assert configured.postgres_orm.dsn.get_secret_value().endswith("@db/app")
    assert "hunter2" not in repr(configured)


def test_process_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("APP_NAME=From file\nAPP_LOG_LEVEL=WARNING\n")
    monkeypatch.setenv("APP_NAME", "From process")

    settings = Settings()

    assert settings.name == "From process"
    assert settings.log_level == "WARNING"


def test_environment_derived_defaults() -> None:
    development = Settings()
    production = Settings(environment="production")

    assert development.resolved_log_format == "console"
    assert development.resolved_docs_enabled is True
    assert production.resolved_log_format == "json"
    assert production.resolved_docs_enabled is False
    assert Settings(environment="production", docs_enabled=True).resolved_docs_enabled is True


def test_settings_and_storage_are_bound_per_application() -> None:
    first = create_app(Settings(environment="test", name="First"))
    second = create_app(Settings(environment="test", name="Second"))
    add_probe(first)
    add_probe(second)

    with (
        TestClient(first, base_url="http://localhost") as first_client,
        TestClient(second, base_url="http://localhost") as second_client,
    ):
        first_probe = first_client.get("/_probe").json()
        second_probe = second_client.get("/_probe").json()

    assert first_probe["name"] == "First"
    assert second_probe["name"] == "Second"
    assert first_probe["storage"] != second_probe["storage"]
    assert not first.dependency_overrides
    assert not second.dependency_overrides


def test_lifespan_preserves_test_dependency_overrides() -> None:
    application = create_app(Settings(environment="test"))
    replacement = Settings(environment="test", name="Overridden")
    application.dependency_overrides[get_config] = lambda: replacement
    add_probe(application)

    with TestClient(application, base_url="http://localhost") as client:
        assert client.get("/_probe").json()["name"] == "Overridden"

    assert application.dependency_overrides[get_config]() is replacement


def test_env_example_documents_every_setting() -> None:
    documented = set(re.findall(r"^#? ?(APP_[A-Z_]+)=", ENV_EXAMPLE.read_text(), re.MULTILINE))
    settings = {name for name, _ in env_fields()}

    assert settings - documented == set(), "add new settings to .env.example"
    assert documented - settings == {"APP_PORT"}, "remove stale settings from .env.example"


def test_no_app_variables_leak_into_tests() -> None:
    assert not [name for name in os.environ if name.startswith("APP_")]


def test_every_setting_has_a_description() -> None:
    assert [name for name, field in env_fields() if not field.description] == []


def test_malformed_encryption_key_is_rejected_without_echo() -> None:
    with pytest.raises(ValidationError) as error:
        Settings(encryption_key=SecretStr("hunter2"))
    assert "hunter2" not in str(error.value)


def test_malformed_key_from_environment_is_not_echoed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "hunter2")

    with pytest.raises(ValidationError) as error:
        load_settings()
    assert "hunter2" not in str(error.value)


def test_database_requires_an_encryption_key() -> None:
    orm = PostgresOrmSettings(dsn=SecretStr("postgresql+psycopg://localhost/app"))

    with (
        pytest.raises(RuntimeError, match="APP_ENCRYPTION_KEY is required"),
        TestClient(create_app(Settings(environment="test", postgres_orm=orm))),
    ):
        pass


def test_owner_dsn_is_a_secret() -> None:
    orm = PostgresOrmSettings(
        dsn=SecretStr("postgresql+psycopg://app@db/app"),
        migration_dsn=SecretStr("postgresql+psycopg://owner:hunter2@db/app"),
    )

    assert "hunter2" not in repr(orm)


def test_shared_port_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().gateway.shared_port == 3128
    monkeypatch.setenv("APP_GATEWAY__SHARED_PORT", "")
    assert Settings().gateway.shared_port is None
    monkeypatch.setenv("APP_GATEWAY__SHARED_PORT", "8080")
    with pytest.raises(ValidationError):
        Settings()
