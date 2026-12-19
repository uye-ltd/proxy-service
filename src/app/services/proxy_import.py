import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final, cast, final
from urllib.parse import unquote
from uuid import UUID, uuid4

from app.services.errors import InvalidInputError
from app.services.models import Details, Endpoint, Proxy, Scheme
from app.services.ports import UnitOfWork
from app.services.proxies import resolve_groups

MAX_LINES: Final[int] = 5000

HOST_PORT: Final[re.Pattern[str]] = re.compile(r"(\[[^\]]+\]|[^:\[\]@]+):([0-9]{1,5})")
COLON_CREDENTIALS: Final[re.Pattern[str]] = re.compile(
    rf"{HOST_PORT.pattern}(?::([^:]+)(?::(.+))?)?"
)


@final
@dataclass(frozen=True, slots=True)
class LineError:
    """Explain why a line was rejected without repeating its content."""

    line: int
    message: str


@final
@dataclass(frozen=True, slots=True)
class ImportReport:
    """Summarize an import by added proxies, duplicate lines and rejected lines."""

    added: int
    duplicates: tuple[int, ...]
    errors: tuple[LineError, ...]


def make_endpoint(
    scheme: str,
    host: str,
    port: str,
    username: str | None,
    password: str | None,
) -> Endpoint:
    """Normalize text values and build a validated endpoint."""
    normalized = scheme.lower()
    if normalized == "socks5h":
        normalized = "socks5"
    if not (port.isascii() and port.isdigit()):
        raise InvalidInputError("Port must be a number")
    return Endpoint(
        scheme=cast("Scheme", normalized),  # Endpoint rejects unknown schemes.
        host=host.strip("[]").lower(),
        port=int(port),
        username=username or None,
        password=password or None,
    )


def parse_line(line: str, default_scheme: str) -> Endpoint:
    """Parse `[scheme://][user:pass@]host:port` or `[scheme://]host:port[:user[:pass]]`."""
    scheme, separator, rest = line.rpartition("://")
    has_scheme = bool(separator)
    rest = rest.rstrip("/")

    credentials, _, address = rest.rpartition("@")
    match = HOST_PORT.fullmatch(address) if credentials else None
    if match is not None:
        username, _, password = credentials.partition(":")
        if has_scheme:
            username, password = unquote(username), unquote(password)
    else:
        # An "@" may also belong to the password in host:port:user:pass.
        match = COLON_CREDENTIALS.fullmatch(rest)
        username, password = (match[3] or "", match[4] or "") if match else ("", "")

    if match is None:
        raise InvalidInputError("Expected scheme://user:pass@host:port or host:port:user:pass")
    return make_endpoint(scheme or default_scheme, match[1], match[2], username, password)


async def import_proxies(
    text: str,
    default_scheme: str,
    details: Details,
    group_ids: Collection[UUID],
    unit_of_work: UnitOfWork,
) -> ImportReport:
    """Add every valid new line in one transaction and report the others."""
    lines = text.splitlines()
    if len(lines) > MAX_LINES:
        raise InvalidInputError(f"Import at most {MAX_LINES} lines at once")

    added: list[Proxy] = []
    duplicates: list[int] = []
    errors: list[LineError] = []
    async with unit_of_work:
        groups = await resolve_groups(group_ids, unit_of_work)
        known = await unit_of_work.proxies.identities()

        for number, raw in enumerate(lines, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                endpoint = parse_line(line, default_scheme)
            except InvalidInputError as exc:
                errors.append(LineError(number, str(exc)))
                continue
            if endpoint.identity in known:
                duplicates.append(number)
                continue
            known.add(endpoint.identity)
            added.append(Proxy(id=uuid4(), endpoint=endpoint, details=details, groups=groups))

        if added:
            await unit_of_work.proxies.add(added)
            await unit_of_work.commit()
    return ImportReport(len(added), tuple(duplicates), tuple(errors))
