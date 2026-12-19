from uuid import uuid4

import pytest

from app.services.errors import InvalidInputError
from app.services.models import Details, Endpoint, ProxyFilter
from app.services.proxies import find_proxies
from app.services.proxy_import import MAX_LINES, import_proxies, parse_line
from tests.contracts.unit_of_work import make_group, make_proxy, save
from tests.fakes import FakeUnitOfWork


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("a.test:80", Endpoint("http", "a.test", 80)),
        ("A.test:80:user", Endpoint("http", "a.test", 80, "user")),
        ("1.2.3.4:80:user:p:a@ss%20", Endpoint("http", "1.2.3.4", 80, "user", "p:a@ss%20")),
        ("user:p%20@a.test:80", Endpoint("http", "a.test", 80, "user", "p%20")),
        ("socks5://user:p%40ss@a.test:1080/", Endpoint("socks5", "a.test", 1080, "user", "p@ss")),
        ("socks5h://[::1]:1080", Endpoint("socks5", "::1", 1080)),
        ("HTTPS://a.test:443:user:pass", Endpoint("https", "a.test", 443, "user", "pass")),
    ],
)
def test_supported_formats(line: str, expected: Endpoint) -> None:
    assert parse_line(line, "http") == expected


@pytest.mark.parametrize("line", ["a.test", "a.test:port", "ftp://a.test:21", "user@a.test", "::"])
def test_unsupported_lines_are_rejected(line: str) -> None:
    with pytest.raises(InvalidInputError):
        parse_line(line, "http")


async def test_import_reports_each_outcome() -> None:
    uow = FakeUnitOfWork()
    group = make_group()
    await save(lambda: uow, group, make_proxy("known.test"))
    text = "\n".join(
        [
            "# comment",
            "known.test:8080:user:other",
            "",
            "new.test:80:user:hunter2",
            "new.test:80:user:hunter3",
            "broken:hunter2",
        ]
    )

    report = await import_proxies(text, "http", Details(country="DE"), {group.id}, uow)

    assert report.added == 1
    assert report.duplicates == (2, 5)
    assert [error.line for error in report.errors] == [6]
    assert "hunter2" not in repr(report)
    [added] = await find_proxies(ProxyFilter(search="new.test"), uow)
    assert added.endpoint.password == "hunter2"
    assert added.details.country == "DE"
    assert added.groups == (group,)


async def test_import_without_new_lines_does_not_commit() -> None:
    uow = FakeUnitOfWork()

    assert (await import_proxies("", "http", Details(), (), uow)).added == 0
    assert uow.commits == 0


async def test_import_rejects_bad_input_as_a_whole() -> None:
    with pytest.raises(InvalidInputError, match="at most"):
        await import_proxies("\n" * (MAX_LINES + 1), "http", Details(), (), FakeUnitOfWork())
    with pytest.raises(InvalidInputError, match="no longer exists"):
        await import_proxies("a.test:80", "http", Details(), {uuid4()}, FakeUnitOfWork())
