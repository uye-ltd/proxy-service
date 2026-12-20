from dataclasses import replace
from uuid import uuid4

import pytest

from app.services.errors import InvalidInputError
from app.services.models import MAX_CONSUMER_NAME, Consumer, Details, Endpoint, Group
from tests.contracts.unit_of_work import make_group


def test_address_puts_ipv6_in_brackets() -> None:
    assert Endpoint("http", "a.test", 80).address == "a.test:80"
    assert Endpoint("socks5", "::1", 1080).address == "[::1]:1080"


@pytest.mark.parametrize(
    "host", ["", "bad host", "-a.test", "a..b", "300.1.1.1", "A.TEST", "x" * 64]
)
def test_invalid_host_is_rejected(host: str) -> None:
    with pytest.raises(InvalidInputError, match="Host"):
        Endpoint("http", host, 80)


@pytest.mark.parametrize("port", [0, 65536])
def test_invalid_port_is_rejected(port: int) -> None:
    with pytest.raises(InvalidInputError, match="Port"):
        Endpoint("http", "a.test", port)


@pytest.mark.parametrize("password", ["", "я" * 128, "line\nbreak"])
def test_invalid_password_is_rejected_without_echo(password: str) -> None:
    with pytest.raises(InvalidInputError, match="Password") as error:
        Endpoint("http", "a.test", 80, "user", password)
    assert not password or password not in str(error.value)


def test_other_endpoint_rules() -> None:
    with pytest.raises(InvalidInputError, match="Scheme"):
        Endpoint("ftp", "a.test", 80)  # type: ignore[arg-type]  # Deliberately invalid.
    with pytest.raises(InvalidInputError, match="requires a username"):
        Endpoint("http", "a.test", 80, None, "secret")


def test_password_is_hidden_from_repr() -> None:
    assert "s3cret" not in repr(Endpoint("http", "a.test", 80, "user", "s3cret"))


def test_details_limits() -> None:
    with pytest.raises(InvalidInputError, match="Country"):
        Details(country="de")
    with pytest.raises(InvalidInputError, match="Comment"):
        Details(comment="x" * 501)


@pytest.mark.parametrize("slug", ["", "Upper", "a--b", "-a", "a" * 64])
def test_invalid_slug_is_rejected(slug: str) -> None:
    with pytest.raises(InvalidInputError, match="Slug"):
        replace(make_group(), slug=slug)


def test_group_needs_a_name() -> None:
    group = make_group()
    with pytest.raises(InvalidInputError, match="Name"):
        Group(id=group.id, slug="a", name="")


@pytest.mark.parametrize("port", [8079, 8200])
def test_gateway_port_is_limited(port: int) -> None:
    with pytest.raises(InvalidInputError, match="between 8080 and 8199"):
        make_group(port=port)


@pytest.mark.parametrize(
    "name", ["", "_a", "-a", ".a", "a b", "a/b", "я", "a\n", "x" * (MAX_CONSUMER_NAME + 1)]
)
def test_invalid_consumer_name_is_rejected_without_echo(name: str) -> None:
    with pytest.raises(InvalidInputError, match="Name") as error:
        Consumer(uuid4(), name)
    assert not name.strip() or name not in str(error.value)


@pytest.mark.parametrize("name", ["a", "Parser_API-2.x", "x" * MAX_CONSUMER_NAME])
def test_valid_consumer_name_is_accepted(name: str) -> None:
    assert Consumer(uuid4(), name).name == name
