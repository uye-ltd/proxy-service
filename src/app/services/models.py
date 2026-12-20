import ipaddress
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Final, Literal, final
from uuid import UUID

from app.services.errors import InvalidInputError

type Scheme = Literal["http", "https", "socks5"]
type CheckStatus = Literal["unknown", "ok", "failed"]
type CheckError = Literal["timeout", "proxy", "connection", "response"]
type Identity = tuple[Scheme, str, int, str | None]

SCHEMES: Final[tuple[Scheme, ...]] = ("http", "https", "socks5")
STATUSES: Final[tuple[CheckStatus, ...]] = ("unknown", "ok", "failed")

MAX_PORT: Final[int] = 65535
MAX_HOST: Final[int] = 253
# RFC 1929 limits SOCKS5 user names and passwords to 255 bytes.
MAX_CREDENTIAL: Final[int] = 255
MAX_NAME: Final[int] = 100
MAX_COMMENT: Final[int] = 500
MAX_SLUG: Final[int] = 63
MAX_CONSUMER_NAME: Final[int] = 253

# Ports that the gateway may open for groups; the range excludes the application port 8000.
GATEWAY_PORTS: Final[range] = range(8080, 8200)

HOSTNAME: Final[re.Pattern[str]] = re.compile(
    r"(?!-)[a-z0-9_-]{1,63}(?<!-)(\.(?!-)[a-z0-9_-]{1,63}(?<!-))*"
)
SLUG: Final[re.Pattern[str]] = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
COUNTRY: Final[re.Pattern[str]] = re.compile(r"[A-Z]{2}")
CONTAINER_NAME: Final[re.Pattern[str]] = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")


def require_length(label: str, value: str | None, limit: int) -> None:
    """Reject text that is longer than its storage column."""
    if value is not None and len(value) > limit:
        raise InvalidInputError(f"{label} must be at most {limit} characters")


def is_host(value: str) -> bool:
    """Accept lower-case host names and IP addresses."""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        # A dotted number that is not an address is a typo, not a host name.
        numeric = value.replace(".", "").isdigit()
        return len(value) <= MAX_HOST and not numeric and HOSTNAME.fullmatch(value) is not None
    return True


def check_credential(label: str, value: str | None) -> None:
    """Reject credentials that a proxy protocol cannot carry."""
    if value is None:
        return
    if not value or len(value.encode()) > MAX_CREDENTIAL:
        raise InvalidInputError(f"{label} must be 1 to {MAX_CREDENTIAL} bytes long")
    if not value.isprintable():
        raise InvalidInputError(f"{label} must not contain control characters")


@final
@dataclass(frozen=True, slots=True)
class Endpoint:
    """Describe how to connect to a proxy server."""

    scheme: Scheme
    host: str
    port: int
    username: str | None = None
    password: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.scheme not in SCHEMES:
            raise InvalidInputError(f"Scheme must be one of {', '.join(SCHEMES)}")
        if not is_host(self.host):
            raise InvalidInputError("Host must be a host name or an IP address")
        if not 1 <= self.port <= MAX_PORT:
            raise InvalidInputError(f"Port must be between 1 and {MAX_PORT}")
        check_credential("Username", self.username)
        check_credential("Password", self.password)
        if self.username is None and self.password is not None:
            raise InvalidInputError("A password requires a username")

    @property
    def identity(self) -> Identity:
        """Return the values that distinguish this proxy from every other one."""
        return self.scheme, self.host, self.port, self.username

    @property
    def address(self) -> str:
        """Return host and port, with IPv6 addresses in brackets."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


@final
@dataclass(frozen=True, slots=True)
class Details:
    """Hold descriptive attributes that do not affect the connection."""

    name: str | None = None
    comment: str | None = None
    country: str | None = None
    provider: str | None = None
    paid_until: date | None = None

    def __post_init__(self) -> None:
        require_length("Name", self.name, MAX_NAME)
        require_length("Comment", self.comment, MAX_COMMENT)
        require_length("Provider", self.provider, MAX_NAME)
        if self.country is not None and COUNTRY.fullmatch(self.country) is None:
            raise InvalidInputError("Country must be a two-letter code such as DE")


@final
@dataclass(frozen=True, slots=True)
class CheckResult:
    """Record the latest availability check of a proxy."""

    status: CheckStatus = "unknown"
    checked_at: datetime | None = None
    latency_ms: int | None = None
    external_ip: str | None = None
    error: CheckError | None = None


@final
@dataclass(frozen=True, slots=True)
class Group:
    """Name a set of proxies that consumers use through one gateway port."""

    id: UUID
    slug: str
    name: str
    port: int | None = None
    # Use one proxy until it fails instead of taking turns.
    sticky: bool = False

    def __post_init__(self) -> None:
        if len(self.slug) > MAX_SLUG or SLUG.fullmatch(self.slug) is None:
            raise InvalidInputError(
                f"Slug must be at most {MAX_SLUG} lower-case letters, digits and single hyphens"
            )
        if not self.name:
            raise InvalidInputError("Name is required")
        require_length("Name", self.name, MAX_NAME)
        if self.port is not None and self.port not in GATEWAY_PORTS:
            raise InvalidInputError(
                f"Gateway port must be between {GATEWAY_PORTS[0]} and {GATEWAY_PORTS[-1]}"
            )


@final
@dataclass(frozen=True, slots=True)
class GroupSummary:
    """Combine a group with the number of its proxies."""

    group: Group
    total: int
    enabled: int


@final
@dataclass(frozen=True, slots=True)
class Consumer:
    """Name an application recognised by its container name and the group it uses."""

    id: UUID
    name: str
    group_id: UUID | None = None
    # Each container of the application keeps its own proxy of a sticky group.
    per_instance: bool = False
    instances: tuple[str, ...] = ()
    last_seen_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.name or len(self.name) > MAX_CONSUMER_NAME:
            raise InvalidInputError(f"Name must be 1 to {MAX_CONSUMER_NAME} characters long")
        if CONTAINER_NAME.fullmatch(self.name) is None:
            raise InvalidInputError(
                "Name must start with a letter or digit and contain only letters, digits, "
                "underscores, dots and hyphens"
            )


@final
@dataclass(frozen=True, slots=True)
class Proxy:
    """Represent a stored proxy independently of its storage adapter."""

    id: UUID
    endpoint: Endpoint
    details: Details = field(default_factory=Details)
    enabled: bool = True
    groups: tuple[Group, ...] = ()
    check: CheckResult = field(default_factory=CheckResult)
    # Grows with every endpoint change, so a check of the previous endpoint can be discarded.
    connection_version: int = 1


@final
@dataclass(frozen=True, slots=True)
class ProxyFilter:
    """Select proxies; unset criteria match everything."""

    search: str | None = None
    group_id: UUID | None = None
    status: CheckStatus | None = None
    enabled: bool | None = None
