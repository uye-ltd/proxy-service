import re
from collections.abc import Iterator
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl, SecretStr, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, SettingsConfigDict


class PostgresOrmSettings(BaseModel):
    """SQLAlchemy async engine used by the ORM adapters and Alembic."""

    dsn: SecretStr = Field(description="SQLAlchemy URL, for example postgresql+psycopg://...")
    migration_dsn: SecretStr | None = Field(
        default=None,
        description="URL of the schema owner; the container then applies migrations at startup",
    )
    pool_size: int = Field(default=5, ge=1, description="Persistent connections in the pool")
    max_overflow: int = Field(default=10, ge=0, description="Extra connections above pool_size")
    pool_timeout: float = Field(default=10.0, gt=0, description="Seconds to wait for a pooled one")
    connect_timeout: int = Field(default=5, gt=0, description="Seconds to establish a connection")


class CheckSettings(BaseModel):
    """Availability checks that request an address through every enabled proxy."""

    enabled: bool = Field(default=True, description="Check enabled proxies in the background")
    url: HttpUrl = Field(
        default=HttpUrl("https://api.ipify.org"),
        description="Service that returns the caller's IP address as plain text",
    )
    interval: float = Field(default=300.0, gt=0, description="Seconds between check runs")
    timeout: float = Field(default=10.0, gt=0, description="Seconds allowed for one check")
    concurrency: int = Field(default=20, ge=1, description="Proxies checked at the same time")


class GatewaySettings(BaseModel):
    """Forward proxy with a port shared by all consumers and a port for every proxy group."""

    enabled: bool = Field(default=True, description="Open the gateway ports of proxy groups")
    host: str = Field(
        default="127.0.0.1",
        description="Address to listen on; the production image sets 0.0.0.0",
    )
    public_host: str = Field(
        default="proxy-service",
        description="Host name of the gateway in the addresses shown to consumers",
    )
    shared_port: int | None = Field(
        default=3128,
        ge=1024,
        lt=8080,
        description=(
            "Port on which consumers are recognised by container name and use the group "
            "assigned to them; below the ports of groups, empty to disable"
        ),
    )
    refresh_interval: float = Field(
        default=5.0,
        gt=0,
        description="Seconds between reloads of groups and proxies from the database",
    )
    connect_timeout: float = Field(
        default=10.0,
        gt=0,
        description="Seconds allowed to reach a proxy, and then to reach the target through it",
    )
    idle_timeout: float = Field(
        default=300.0,
        gt=0,
        description="Seconds without traffic after which a connection is closed",
    )
    attempts: int = Field(default=3, ge=1, description="Proxies tried for one connection")
    cooldown: float = Field(
        default=60.0,
        ge=0,
        description="Seconds during which a proxy that failed is tried last",
    )

    @field_validator("shared_port", mode="before")
    @classmethod
    def allow_empty_port(cls, value: object) -> object:
        """Treat an empty environment variable as a disabled port."""
        return None if value == "" else value


class Settings(BaseSettings):
    """Load application and optional storage settings from the environment."""

    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_file=".env",
        env_nested_delimiter="__",
        extra="ignore",
        hide_input_in_errors=True,
    )

    name: str = Field(
        default="Proxy Service", description="OpenAPI title and telemetry service name"
    )
    environment: Literal["development", "production", "test"] = Field(
        default="development",
        description="Deployment environment",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Root log level",
    )
    log_format: Literal["json", "console"] | None = Field(
        default=None,
        description="Log renderer; console in development and json otherwise",
    )
    docs_enabled: bool | None = Field(
        default=None,
        description="Serve /docs and /openapi.json; disabled in production",
    )
    cors_origins: list[str] = Field(
        default_factory=list,
        description="Browser origins allowed by CORS; empty disables CORS",
    )
    cors_allow_credentials: bool = Field(
        default=False,
        description="Allow cookies and credentials in CORS requests",
    )
    cors_allow_headers: list[str] = Field(
        default_factory=lambda: ["Authorization", "Content-Type", "X-Request-ID"],
        description="Request headers allowed by CORS",
    )
    allowed_hosts: list[str] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1"],
        description="Accepted Host headers; localhost is always allowed for probes",
    )
    otlp_endpoint: str | None = Field(
        default=None,
        description="OTLP/HTTP traces endpoint; tracing is off when unset",
    )
    readiness_timeout: float = Field(
        default=2.0,
        gt=0,
        description="Seconds allowed for each storage readiness probe",
    )
    readiness_cache_ttl: float = Field(
        default=5.0,
        ge=0,
        description="Seconds to reuse the last readiness result",
    )
    encryption_key: SecretStr | None = Field(
        default=None,
        description="Key for stored proxy passwords, 64 hex characters; required with a database",
    )
    check: CheckSettings = Field(default_factory=CheckSettings)
    gateway: GatewaySettings = Field(default_factory=GatewaySettings)
    postgres_orm: PostgresOrmSettings | None = None

    @field_validator("encryption_key")
    @classmethod
    def check_encryption_key(cls, value: SecretStr | None) -> SecretStr | None:
        """Reject a malformed key at startup."""
        if value is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", value.get_secret_value()):
            raise ValueError("must be 64 hexadecimal characters")
        return value

    @property
    def resolved_log_format(self) -> Literal["json", "console"]:
        """Select the explicit log format or the environment default."""
        if self.log_format is not None:
            return self.log_format
        return "console" if self.environment == "development" else "json"

    @property
    def resolved_docs_enabled(self) -> bool:
        """Select the explicit docs setting or the environment default."""
        if self.docs_enabled is not None:
            return self.docs_enabled
        return self.environment != "production"


def nested_model(field: FieldInfo) -> type[BaseModel] | None:
    """Return the settings model of an optional nested section, if the field is one."""
    for candidate in getattr(field.annotation, "__args__", (field.annotation,)):
        if isinstance(candidate, type) and issubclass(candidate, BaseModel):
            return candidate
    return None


def env_fields(
    model: type[BaseModel] = Settings,
    prefix: str = "APP_",
) -> Iterator[tuple[str, FieldInfo]]:
    """Yield every leaf setting with its environment variable name."""
    for name, field in model.model_fields.items():
        variable = f"{prefix}{name.upper()}"
        section = nested_model(field)
        if section is None:
            yield variable, field
        else:
            yield from env_fields(section, f"{variable}__")


def load_settings() -> Settings:
    """Load environment and .env settings for one application instance."""
    return Settings()
