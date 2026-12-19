import asyncio
import ipaddress
import re
from dataclasses import dataclass
from http import HTTPStatus
from typing import Final, Literal, final

from app.infra.gateway.relay import Stream

type TunnelProtocol = Literal["connect", "socks5"]
type RefusalStatus = Literal[400, 502, 503]

HEAD_END: Final[bytes] = b"\r\n\r\n"
MAX_PORT: Final[int] = 65535
HTTP_PORT: Final[int] = 80

HOST: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9._-]{1,253}")
TOKEN: Final[re.Pattern[str]] = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
STATUS_LINE: Final[re.Pattern[str]] = re.compile(r"HTTP/1\.[01] ([1-5][0-9]{2})(?: .*)?")

# Safe methods, which may be sent again through another proxy.
REPEATABLE: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
# Headers that describe one connection and are not forwarded (RFC 9110, section 7.6.1).
HOP_BY_HOP: Final[frozenset[str]] = frozenset(
    {"connection", "keep-alive", "te", "upgrade", "proxy-connection", "proxy-authorization"}
)

SOCKS_VERSION: Final[int] = 5
SOCKS_CONNECT: Final[int] = 1
SOCKS_NO_AUTH: Final[int] = 0
SOCKS_IPV4: Final[int] = 1
SOCKS_DOMAIN: Final[int] = 3
SOCKS_IPV6: Final[int] = 4

SOCKS_GENERAL_FAILURE: Final[int] = 1
SOCKS_HOST_UNREACHABLE: Final[int] = 4
SOCKS_COMMAND_NOT_SUPPORTED: Final[int] = 7
SOCKS_ADDRESS_NOT_SUPPORTED: Final[int] = 8

type Header = tuple[str, str]


@final
class RequestError(Exception):
    """Report an unusable client request together with the reply to send."""

    def __init__(self, reply: bytes) -> None:
        self.reply = reply
        super().__init__("Invalid gateway request")


@final
@dataclass(frozen=True, slots=True)
class Target:
    """Name the server that a client wants to reach; the gateway never resolves it."""

    host: str
    port: int

    @property
    def authority(self) -> str:
        """Return host and port, with IPv6 addresses in brackets."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


@final
@dataclass(frozen=True, slots=True)
class TunnelRequest:
    """Ask for a byte tunnel to a target."""

    protocol: TunnelProtocol
    target: Target


@final
@dataclass(frozen=True, slots=True)
class HttpRequest:
    """Ask for one plain HTTP exchange."""

    method: str
    target: Target
    path: str
    version: str
    headers: tuple[Header, ...]

    @property
    def repeatable(self) -> bool:
        """Tell whether the request is safe and has no body."""
        names = {name.lower() for name, _ in self.headers}
        return self.method in REPEATABLE and not names & {"content-length", "transfer-encoding"}

    def render(self, *, absolute: bool, authorization: str | None = None) -> bytes:
        """Build the request head for an HTTP proxy (absolute form) or for the target itself."""
        host = self.target.authority.removesuffix(f":{HTTP_PORT}")
        location = f"http://{host}{self.path or '/'}" if absolute else self.path or "/"
        headers = [("Host", host)]
        headers += [item for item in end_to_end(self.headers) if item[0].lower() != "host"]
        if authorization is not None:
            headers.append(("Proxy-Authorization", authorization))
        return render_head(f"{self.method} {location} {self.version}", headers)


type Request = TunnelRequest | HttpRequest


def end_to_end(headers: tuple[Header, ...]) -> list[Header]:
    """Drop the headers that apply only to the connection they arrived on."""
    listed = {
        name.strip().lower()
        for header, value in headers
        if header.lower() == "connection"
        for name in value.split(",")
    }
    # A sender may list any header, but without its length a body cannot be delimited.
    dropped = HOP_BY_HOP | (listed - {"content-length", "transfer-encoding", "host"})
    return [item for item in headers if item[0].lower() not in dropped]


def render_head(start_line: str, headers: list[Header]) -> bytes:
    """Build a message head; every plain HTTP connection carries one exchange."""
    lines = [start_line, *(f"{name}: {value}" for name, value in headers), "Connection: close"]
    return "\r\n".join([*lines, "", ""]).encode("latin-1")


def parse_head(head: bytes) -> tuple[str, tuple[Header, ...]]:
    """Split a message head, or raise `ValueError` when a line is ambiguous."""
    start_line, *lines = head.removesuffix(HEAD_END).decode("latin-1").split("\r\n")
    if any(char in line for line in (start_line, *lines) for char in "\r\n\0"):
        raise ValueError("Invalid line ending")

    headers = []
    for line in lines:
        name, separator, value = line.partition(":")
        if not separator or TOKEN.fullmatch(name) is None:
            raise ValueError("Invalid header")
        headers.append((name, value.strip(" \t")))
    return start_line, tuple(headers)


def parse_status(start_line: str) -> int:
    """Return the status code of a response, or raise `ValueError`."""
    match = STATUS_LINE.fullmatch(start_line)
    if match is None:
        raise ValueError("Invalid status line")
    return int(match[1])


def make_target(host: str, port: int) -> Target:
    """Validate a target, whose name is later written into requests to proxies."""
    if not 1 <= port <= MAX_PORT:
        raise ValueError("Invalid port")
    if ":" in host:
        host = str(ipaddress.IPv6Address(host))
    elif HOST.fullmatch(host) is None:
        raise ValueError("Invalid host")
    return Target(host, port)


def parse_authority(text: str, default_port: int | None = None) -> Target:
    """Parse `host:port` with an optional bracketed IPv6 address."""
    match = re.fullmatch(r"(?:\[([^\[\]]+)\]|([^:\[\]]+))(?::([0-9]{1,5}))?", text)
    if match is None:
        raise ValueError("Invalid authority")
    port = int(match[3]) if match[3] else default_port
    if port is None:
        raise ValueError("Port is required")
    return make_target(match[1] or match[2], port)


def parse_request(head: bytes) -> Request:
    """Parse a proxy request, or raise `ValueError`."""
    start_line, headers = parse_head(head)
    method, location, version = start_line.split(" ")
    if TOKEN.fullmatch(method) is None or version not in {"HTTP/1.0", "HTTP/1.1"}:
        raise ValueError("Invalid request line")
    if method == "CONNECT":
        return TunnelRequest("connect", parse_authority(location))

    match = re.fullmatch(r"http://([^/?#]+)([^#]*)(?:#.*)?", location, re.IGNORECASE)
    if match is None:
        raise ValueError("An absolute http:// URL is required")
    authority, path = match[1].rpartition("@")[2], match[2]
    if path.startswith("?"):
        path = f"/{path}"
    target = parse_authority(authority, HTTP_PORT)
    return HttpRequest(method, target, path, version, headers)


def http_reply(status: RefusalStatus, message: str) -> bytes:
    """Build an error response that closes the connection."""
    body = f"{message}\n".encode()
    headers = [("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(body)))]
    return render_head(f"HTTP/1.1 {status} {HTTPStatus(status).phrase}", headers) + body


def socks_reply(code: int) -> bytes:
    """Build a SOCKS5 reply without a bound address."""
    return bytes((SOCKS_VERSION, code, 0, SOCKS_IPV4, 0, 0, 0, 0, 0, 0))


def acceptance(request: TunnelRequest) -> bytes:
    """Build the reply after which the tunnel starts."""
    if request.protocol == "socks5":
        return socks_reply(0)
    return b"HTTP/1.1 200 Connection established\r\n\r\n"


def refusal(request: Request, status: Literal[502, 503]) -> bytes:
    """Build the reply for a request that no proxy can serve."""
    unreachable = status == 502  # noqa: PLR2004 - HTTP status
    if isinstance(request, TunnelRequest) and request.protocol == "socks5":
        return socks_reply(SOCKS_HOST_UNREACHABLE if unreachable else SOCKS_GENERAL_FAILURE)
    message = "No proxy could reach the target" if unreachable else "The group has no proxies"
    return http_reply(status, message)


async def read_socks_address(reader: asyncio.StreamReader, kind: int) -> str:
    """Read the address of a SOCKS5 message, or raise `ValueError` for an unknown kind."""
    match kind:
        case 1:
            return str(ipaddress.IPv4Address(await reader.readexactly(4)))
        case 3:
            [length] = await reader.readexactly(1)
            return (await reader.readexactly(length)).decode("ascii")
        case 4:
            return str(ipaddress.IPv6Address(await reader.readexactly(16)))
        case _:
            raise ValueError("Unknown address type")


async def read_socks_request(client: Stream) -> TunnelRequest:
    """Complete the SOCKS5 greeting and read the request (RFC 1928)."""
    [count] = await client.reader.readexactly(1)
    if SOCKS_NO_AUTH not in await client.reader.readexactly(count):
        raise RequestError(bytes((SOCKS_VERSION, 0xFF)))
    client.writer.write(bytes((SOCKS_VERSION, SOCKS_NO_AUTH)))
    await client.writer.drain()

    version, command, _, kind = await client.reader.readexactly(4)
    try:
        host = await read_socks_address(client.reader, kind)
        port = int.from_bytes(await client.reader.readexactly(2))
        target = make_target(host, port)
    except ValueError as exc:
        raise RequestError(socks_reply(SOCKS_ADDRESS_NOT_SUPPORTED)) from exc
    if version != SOCKS_VERSION or command != SOCKS_CONNECT:
        raise RequestError(socks_reply(SOCKS_COMMAND_NOT_SUPPORTED))
    return TunnelRequest("socks5", target)


async def read_request(client: Stream) -> Request:
    """Detect the protocol by the first byte and read one request."""
    first = await client.reader.readexactly(1)
    if first[0] == SOCKS_VERSION:
        return await read_socks_request(client)
    try:
        return parse_request(first + await client.reader.readuntil(HEAD_END))
    except (ValueError, asyncio.LimitOverrunError) as exc:
        reply = http_reply(400, "Send a CONNECT request or an absolute http:// URL")
        raise RequestError(reply) from exc
