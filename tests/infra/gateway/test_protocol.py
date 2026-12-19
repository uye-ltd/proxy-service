import asyncio
from typing import Literal

import pytest

from app.infra.gateway.protocol import (
    HttpRequest,
    Target,
    TunnelRequest,
    make_target,
    parse_head,
    parse_request,
    parse_status,
    read_socks_address,
    refusal,
)


def parse_http(request: str) -> HttpRequest:
    parsed = parse_request(request.encode())
    assert isinstance(parsed, HttpRequest)
    return parsed


@pytest.mark.parametrize(
    ("authority", "target"),
    [
        ("a.test:443", Target("a.test", 443)),
        ("[2001:DB8::1]:443", Target("2001:db8::1", 443)),
    ],
)
def test_connect_request(authority: str, target: Target) -> None:
    request = parse_request(f"CONNECT {authority} HTTP/1.1\r\n\r\n".encode())

    assert request == TunnelRequest("connect", target)


@pytest.mark.parametrize(
    ("url", "absolute", "path", "host"),
    [
        ("http://a.test", "http://a.test/", "/", "a.test"),
        ("HTTP://u:p@a.test:81/x?y#z", "http://a.test:81/x?y", "/x?y", "a.test:81"),
        ("http://a.test?q=http://b", "http://a.test/?q=http://b", "/?q=http://b", "a.test"),
        ("http://[::1]:80/", "http://[::1]/", "/", "[::1]"),
    ],
)
def test_http_request_is_rewritten(url: str, absolute: str, path: str, host: str) -> None:
    request = parse_http(
        f"GET {url} HTTP/1.1\r\nHost: other\r\nProxy-Authorization: x\r\nProxy-Connection: y\r\n"
        "Connection: X-Hop, Keep-Alive\r\nX-Hop: 1\r\nUpgrade: h2c\r\nAccept: */*\r\n\r\n"
    )

    assert request.render(absolute=True, authorization="Basic abc").decode() == (
        f"GET {absolute} HTTP/1.1\r\nHost: {host}\r\nAccept: */*\r\n"
        "Proxy-Authorization: Basic abc\r\nConnection: close\r\n\r\n"
    )
    assert request.render(absolute=False).decode() == (
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nAccept: */*\r\nConnection: close\r\n\r\n"
    )


def test_only_safe_requests_without_a_body_are_repeatable() -> None:
    assert parse_http("GET http://a.test/ HTTP/1.1\r\n\r\n").repeatable
    assert not parse_http("POST http://a.test/ HTTP/1.1\r\n\r\n").repeatable
    with_body = parse_http("GET http://a.test/ HTTP/1.1\r\nContent-Length: 1\r\n\r\n")
    assert not with_body.repeatable


def test_body_length_survives_the_connection_header() -> None:
    request = parse_http(
        "POST http://a.test/ HTTP/1.1\r\nConnection: content-length\r\nContent-Length: 1\r\n\r\n"
    )

    assert b"Content-Length: 1\r\n" in request.render(absolute=False)


@pytest.mark.parametrize(
    "request_head",
    [
        "GET / HTTP/1.1",
        "GET https://a.test/ HTTP/1.1",
        "GET http://a.test/ HTTP/2",
        "GET http://a.test/",
        "G:T http://a.test/ HTTP/1.1",
        "GET http://a_b!/ HTTP/1.1",
        "GET http://[zz:]/ HTTP/1.1",
        "GET http://[::1/ HTTP/1.1",
        "CONNECT a.test HTTP/1.1",
        "CONNECT a.test:0 HTTP/1.1",
        "CONNECT a.test:65536 HTTP/1.1",
        "CONNECT a.test:443 HTTP/1.1\r\nno separator",
        "CONNECT a.test:443 HTTP/1.1\r\nName : value",
        "CONNECT a.test:443 HTTP/1.1\r\nA: b\nC: d",
    ],
)
def test_ambiguous_request_is_rejected(request_head: str) -> None:
    with pytest.raises(ValueError, match=r".+"):
        parse_request(f"{request_head}\r\n\r\n".encode())


def test_target_cannot_inject_headers() -> None:
    with pytest.raises(ValueError, match="host"):
        make_target("a.test\r\nX", 80)


def test_status_line() -> None:
    assert parse_status(parse_head(b"HTTP/1.0 204\r\n\r\n")[0]) == 204
    with pytest.raises(ValueError, match="status"):
        parse_status("SSH-2.0-OpenSSH")


@pytest.mark.parametrize(
    ("kind", "data", "host"),
    [(1, bytes((192, 0, 2, 1)), "192.0.2.1"), (3, b"\x06a.test", "a.test"), (4, bytes(16), "::")],
)
async def test_socks_addresses(kind: int, data: bytes, host: str) -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(data)

    assert await read_socks_address(reader, kind) == host


@pytest.mark.parametrize(("status", "code"), [(502, 4), (503, 1)])
def test_refusal_matches_the_protocol(status: Literal[502, 503], code: int) -> None:
    target = Target("a.test", 443)

    assert refusal(TunnelRequest("socks5", target), status)[:2] == bytes((5, code))
    assert refusal(TunnelRequest("connect", target), status).startswith(b"HTTP/1.1 %d " % status)
