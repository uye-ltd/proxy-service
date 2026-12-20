import asyncio
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.services.models import CheckResult, Consumer, Details, Endpoint, Proxy
from app.web.proxies import by_line
from app.web.rendering import line_class, paid_state
from tests.contracts.unit_of_work import make_group, make_proxy, save
from tests.fakes import FakeChecker, FakeUnitOfWork


@pytest.fixture
def admin(client: TestClient, registry: FakeUnitOfWork) -> TestClient:
    """Send the header that browsers add to requests from the same site."""
    client.headers["Origin"] = "http://localhost"
    client.follow_redirects = False
    return client


def stored(registry: FakeUnitOfWork) -> Proxy:
    [proxy] = registry.state.proxies.values()
    return proxy


def seed(registry: FakeUnitOfWork, **changes: object) -> Proxy:
    proxy = make_proxy("proxy.test", **changes)
    asyncio.run(save(lambda: registry, *proxy.groups, proxy))
    return proxy


FORM = {"scheme": "socks5", "host": " Proxy.Test ", "port": "1080", "enabled": "on"}


def test_home_opens_the_proxy_list(admin: TestClient) -> None:
    for path in ("/", "/admin"):
        assert admin.get(path).headers["Location"] == "/admin/proxies"


def test_pages_carry_protective_headers(admin: TestClient) -> None:
    headers = admin.get("/admin/proxies").headers

    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert "font-src 'self'" in headers["Content-Security-Policy"]
    assert "unsafe" not in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "same-origin"
    assert headers["X-Frame-Options"] == "DENY"


def test_static_files_of_the_layout_exist(admin: TestClient) -> None:
    page = admin.get("/admin/proxies").text
    paths = re.findall(r'(?:href|src)="(/admin/static/[^"]+)"', page)

    assert len(paths) == 4
    assert [admin.get(path).status_code for path in paths] == [200] * 4


def test_fonts_of_the_stylesheet_exist(admin: TestClient) -> None:
    fonts = re.findall(r'url\("([^"]+)"\)', admin.get("/admin/static/admin.css").text)

    assert len(fonts) == 2
    assert [admin.get(f"/admin/static/{font}").status_code for font in fonts] == [200] * 2


@pytest.mark.parametrize(
    ("port", "expected"),
    [(None, "line-none"), (8080, "line-1"), (8087, "line-8"), (8088, "line-1")],
)
def test_gateway_port_sets_the_line_color(port: int | None, expected: str) -> None:
    assert line_class(port) == expected


def test_proxies_are_listed_once_by_line() -> None:
    first, second = make_group("first", 8081), make_group("second", 8080)
    closed = make_group("closed")
    both = make_proxy("both.test", groups=(first, second))
    other = make_proxy("other.test", groups=(second,))
    without_port = make_proxy("closed.test", groups=(closed,))
    alone = make_proxy("alone.test")
    proxies = [alone, without_port, both, other]

    assert by_line(proxies) == [
        (second, [other]),
        (first, [both]),
        (closed, [without_port]),
        (None, [alone]),
    ]
    assert by_line([both, other], second.id) == [(second, [both, other])]


def test_list_uses_the_line_colors(admin: TestClient, registry: FakeUnitOfWork) -> None:
    seed(registry, groups=(make_group(port=8081),))

    assert '<tbody class="line-2">' in admin.get("/admin/proxies").text


def test_row_keeps_its_line_after_an_action(admin: TestClient, registry: FakeUnitOfWork) -> None:
    first, second = make_group("first", 8080), make_group("second", 8081)
    proxy = seed(registry, groups=(first, second))
    other = '<span class="line-name line-1">First</span>'

    page = admin.get(f"/admin/proxies?group={second.id}").text
    assert '<tbody class="line-2">' in page
    assert other in page

    for action in ("check", "enabled"):
        url = f"/admin/proxies/{proxy.id}/{action}?line={second.id}"
        assert url in page
        row = admin.post(url, data={"enabled": "true"}).text
        assert other in row
        assert "line-name line-2" not in row


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.test"},
        {"Origin": "null"},
        {"Origin": ""},
        {"Origin": "http://localhost", "Sec-Fetch-Site": "cross-site"},
        {"Origin": "http://localhost", "Sec-Fetch-Site": "same-site"},
    ],
)
def test_changes_from_other_sites_are_rejected(
    admin: TestClient, registry: FakeUnitOfWork, headers: dict[str, str]
) -> None:
    proxy = seed(registry)

    assert admin.post("/admin/proxies", data=FORM, headers=headers).status_code == 403
    assert admin.delete(f"/admin/proxies/{proxy.id}", headers=headers).status_code == 403
    assert stored(registry) == proxy


def test_same_origin_fetch_metadata_is_accepted(admin: TestClient) -> None:
    headers = {"Origin": "null", "Sec-Fetch-Site": "same-origin"}

    assert admin.post("/admin/proxies", data=FORM, headers=headers).status_code == 303


def test_password_never_appears_in_pages(
    admin: TestClient, registry: FakeUnitOfWork, checker: FakeChecker
) -> None:
    group = make_group()
    proxy = seed(registry, groups=(group,))
    url = f"/admin/proxies/{proxy.id}"
    secret = {"scheme": "http", "host": "bad host", "port": "1", "username": "u"}

    responses = [
        admin.get("/admin/proxies"),
        admin.get(url),
        admin.get("/admin/groups"),
        admin.get(f"/admin/groups/{group.id}"),
        admin.get("/admin/services"),
        admin.post(f"{url}/check"),
        admin.post(f"{url}/enabled", data={"enabled": "false"}),
        admin.post(url, data={**secret, "password": "s3cret"}),
        admin.post("/admin/proxies", data={**secret, "password": "s3cret"}),
        admin.post("/admin/proxies/import", data={"scheme": "http", "lines": "bad:s3cret"}),
    ]

    assert [r.status_code for r in responses] == [200] * 7 + [422, 422, 200]
    assert not [r.url for r in responses if "s3cret" in r.text]


def test_list_shows_status_and_applies_filters(admin: TestClient, registry: FakeUnitOfWork) -> None:
    group = make_group()
    today = datetime.now(UTC)
    working = make_proxy(
        "working.test",
        groups=(group,),
        check=CheckResult("ok", today, 87, "203.0.113.7"),
        details=Details("<b>Name</b>", paid_until=today.date() - timedelta(days=1)),
    )
    failed = make_proxy("failed.test", check=CheckResult("failed", today, error="timeout"))
    asyncio.run(save(lambda: registry, group, working, failed))

    page = admin.get("/admin/proxies").text
    for text in ("87 ms", "203.0.113.7", "Timed out", "Expired", "&lt;b&gt;Name", "2 proxies"):
        assert text in page

    for query in ("status=ok", f"group={group.id}", "search=WORKING"):
        page = admin.get(f"/admin/proxies?{query}").text
        assert "working.test" in page
        assert "failed.test" not in page

    assert "2 proxies" in admin.get("/admin/proxies?status=x&group=x").text
    assert "No proxies match" in admin.get("/admin/proxies?search=absent").text


def test_empty_list_invites_to_add(admin: TestClient) -> None:
    assert "No proxies yet" in admin.get("/admin/proxies").text
    assert "No groups yet" in admin.get("/admin/groups").text
    assert "Add proxy" in admin.get("/admin/proxies/new").text


def test_create_proxy(admin: TestClient, registry: FakeUnitOfWork) -> None:
    group = make_group()
    asyncio.run(save(lambda: registry, group))
    data = {
        **FORM,
        "username": "user",
        "password": " spaced ",
        "country": "de",
        "paid_until": "2027-01-31",
        "selected": str(group.id),
    }

    response = admin.post("/admin/proxies", data=data)

    assert response.headers["Location"] == "/admin/proxies"
    proxy = stored(registry)
    assert proxy.endpoint == Endpoint("socks5", "proxy.test", 1080, "user", " spaced ")
    assert proxy.details.country == "DE"
    assert proxy.groups == (group,)
    assert proxy.enabled


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"port": "x"}, "Port must be a number"),
        ({"paid_until": "soon"}, "Paid until must be a date"),
        ({"selected": "x"}, "invalid item"),
        ({"selected": str(uuid4())}, "no longer exists"),
    ],
)
def test_invalid_proxy_shows_the_form_again(
    admin: TestClient, registry: FakeUnitOfWork, changes: dict[str, str], message: str
) -> None:
    response = admin.post("/admin/proxies", data={**FORM, "comment": "kept", **changes})

    assert response.status_code == 422
    assert message in response.text
    assert 'value="kept"' in response.text
    assert not registry.state.proxies


@pytest.mark.parametrize(
    ("changes", "password"),
    [({}, "s3cret"), ({"password": "new"}, "new"), ({"clear_password": "on"}, None)],
)
def test_password_is_kept_replaced_or_removed(
    admin: TestClient, registry: FakeUnitOfWork, changes: dict[str, str], password: str | None
) -> None:
    proxy = seed(registry)
    data = {"scheme": "http", "host": "proxy.test", "port": "8080", "username": "user"}

    response = admin.post(f"/admin/proxies/{proxy.id}", data={**data, **changes})

    assert response.status_code == 303
    assert stored(registry).endpoint.password == password
    assert not stored(registry).enabled


def test_url_field_is_not_submitted(admin: TestClient, registry: FakeUnitOfWork) -> None:
    proxy = seed(registry)
    new = admin.get("/admin/proxies/new").text
    edit = admin.get(f"/admin/proxies/{proxy.id}").text

    for page in (new, edit):
        [field] = re.findall(r'<input id="url"[^>]*>', page)
        assert "name=" not in field
        assert "value=" not in field
    assert "The saved password is not shown." not in new
    assert "The saved password is not shown." in edit


def test_duplicate_update_is_explained(admin: TestClient, registry: FakeUnitOfWork) -> None:
    first, second = make_proxy("a.test"), make_proxy("b.test")
    asyncio.run(save(lambda: registry, first, second))
    data = {"scheme": "http", "host": "a.test", "port": "8080", "username": "user"}

    response = admin.post(f"/admin/proxies/{second.id}", data=data)

    assert response.status_code == 422
    assert "already exists" in response.text
    assert "keep the saved password" in response.text


def test_row_actions(admin: TestClient, registry: FakeUnitOfWork, checker: FakeChecker) -> None:
    proxy = seed(registry)
    url = f"/admin/proxies/{proxy.id}"

    checked = admin.post(f"{url}/check")
    assert checked.text.lstrip().startswith("<tr")
    assert "42 ms" in checked.text
    assert checker.checked == [proxy.endpoint]

    assert "Turn on" in admin.post(f"{url}/enabled", data={"enabled": "false"}).text
    assert stored(registry) == replace(proxy, check=checker.result, enabled=False)
    assert "Turn off" in admin.post(f"{url}/enabled", data={"enabled": "true"}).text

    deleted = admin.delete(url)
    assert (deleted.status_code, deleted.text) == (200, "")
    assert not registry.state.proxies


def test_import_reports_lines(admin: TestClient, registry: FakeUnitOfWork) -> None:
    assert "one per line" in admin.get("/admin/proxies/import").text
    lines = "a.test:80\r\na.test:80\r\nbroken"

    page = admin.post("/admin/proxies/import", data={"scheme": "socks5", "lines": lines}).text

    assert "1 added." in page
    assert "Skipped lines: 2" in page
    assert "Line 3: Expected" in page
    assert stored(registry).endpoint.scheme == "socks5"

    invalid = admin.post("/admin/proxies/import", data={"lines": "a.test:81", "country": "x"})
    assert invalid.status_code == 422
    assert "two-letter" in invalid.text


def test_group_lifecycle(admin: TestClient, registry: FakeUnitOfWork) -> None:
    proxy = seed(registry)

    assert 'value="8080"' in admin.get("/admin/groups").text
    created = admin.post("/admin/groups", data={"name": "Main", "slug": "main", "port": "8080"})
    url = created.headers["Location"]
    assert "http://proxy-service:8080" in admin.get(url).text
    assert "http://proxy-service:8080" in admin.get("/admin/groups").text
    assert 'value="8081"' in admin.get("/admin/groups").text

    saved = admin.post(url, data={"name": "Renamed", "selected": str(proxy.id)})
    assert saved.headers["Location"] == "/admin/groups"
    assert [group.name for group in stored(registry).groups] == ["Renamed"]
    assert "1 of 1" in admin.get("/admin/groups").text
    assert "checked" in admin.get(url).text
    assert "until it has a gateway port" in admin.get(url).text
    assert "No port" in admin.get("/admin/groups").text

    assert admin.post(url, data={"name": ""}).status_code == 422
    for slug, message in [("main", "already exists"), ("Bad slug", "Slug must be")]:
        rejected = admin.post("/admin/groups", data={"name": "Other", "slug": slug})
        assert rejected.status_code == 422
        assert message in rejected.text

    admin.post("/admin/groups", data={"name": "Other", "slug": "other", "port": "8085"})
    for port, message in [("8085", "already uses"), ("80", "between"), ("x", "a number")]:
        rejected = admin.post(url, data={"name": "Main", "port": port})
        assert rejected.status_code == 422
        assert message in rejected.text

    assert admin.delete(url).status_code == 200
    assert stored(registry).groups == ()


def test_group_keeps_one_proxy_when_selected(admin: TestClient, registry: FakeUnitOfWork) -> None:
    proxy = seed(registry)
    data = {"name": "Main", "slug": "main", "sticky": "on"}

    rejected = admin.post("/admin/groups", data={**data, "slug": "Bad slug"})
    assert " checked>" in rejected.text
    url = admin.post("/admin/groups", data=data).headers["Location"]
    assert " checked>" in admin.get(url).text
    assert "One at a time" in admin.get("/admin/groups").text

    admin.post(url, data={**data, "selected": str(proxy.id)})
    assert [group.sticky for group in stored(registry).groups] == [True]

    admin.post(url, data={"name": "Main"})
    assert "checked" not in admin.get(url).text
    assert "One at a time" not in admin.get("/admin/groups").text


def test_errors_are_pages_but_htmx_gets_problem_details(admin: TestClient) -> None:
    url = f"/admin/proxies/{uuid4()}"

    page = admin.get(url)
    assert page.status_code == 404
    assert page.headers["Content-Type"].startswith("text/html")
    assert "was not found" in page.text
    assert admin.get("/admin/proxies/not-an-id").status_code == 404

    problem = admin.post(f"{url}/enabled", headers={"HX-Request": "true"})
    assert problem.status_code == 404
    assert problem.json()["detail"].endswith("was not found")


def test_missing_database_is_explained(client: TestClient) -> None:
    response = client.get("/admin/proxies")

    assert response.status_code == 503
    assert "postgres_orm is not configured" in response.text


def test_payment_dates_are_classified() -> None:
    today = datetime.now(UTC).date()

    assert paid_state(today - timedelta(days=1)) == "expired"
    assert paid_state(today) == "soon"
    assert paid_state(today + timedelta(days=30)) == "fine"


def seed_consumer(
    registry: FakeUnitOfWork,
    name: str = "parser-api",
    group_id: UUID | None = None,
    instances: tuple[str, ...] = (),
    last_seen_at: datetime | None = None,
) -> Consumer:
    consumer = Consumer(
        id=uuid4(),
        name=name,
        group_id=group_id,
        instances=instances,
        last_seen_at=last_seen_at,
    )
    registry.state.consumers[consumer.id] = consumer
    return consumer


def only_consumer(registry: FakeUnitOfWork) -> Consumer:
    [consumer] = registry.state.consumers.values()
    return consumer


def test_services_list_shows_unassigned_first(admin: TestClient, registry: FakeUnitOfWork) -> None:
    group = make_group()
    asyncio.run(save(lambda: registry, group))
    seed_consumer(
        registry, "alpha", group_id=group.id, last_seen_at=datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    )
    seed_consumer(registry, "zeta", instances=("zeta-1", "zeta-2"))

    page = admin.get("/admin/services").text

    assert page.index("zeta") < page.index("alpha")
    assert page.count("No group: connections are refused") == 1
    assert "zeta-1, zeta-2" in page
    assert "02 Jan 03:04 UTC" in page
    assert "Never connected" in page
    assert "HTTP_PROXY=http://proxy-service:3128" in page
    assert "NO_PROXY=localhost,127.0.0.1,proxy-service" in page
    assert 'aria-label="Group of alpha"' in page
    assert 'aria-label="Delete zeta"' in page
    assert 'Applies in groups set to "Use one proxy while it works".' in page
    assert "appears again, without a group, when it next connects" in page


def test_services_empty_state(admin: TestClient) -> None:
    assert "appears here after its first connection" in admin.get("/admin/services").text


def test_service_lifecycle(admin: TestClient, registry: FakeUnitOfWork) -> None:
    group = make_group()
    asyncio.run(save(lambda: registry, group))

    added = admin.post("/admin/services", data={"name": " parser-api ", "group": str(group.id)})
    assert added.headers["Location"] == "/admin/services"
    consumer = only_consumer(registry)
    assert (consumer.name, consumer.group_id, consumer.per_instance) == (
        "parser-api",
        group.id,
        False,
    )
    url = f"/admin/services/{consumer.id}"

    assert admin.post(url, data={"group": str(group.id), "per_instance": "on"}).status_code == 303
    assert only_consumer(registry).per_instance is True
    assert admin.post(url, data={"group": str(group.id)}).status_code == 303
    assert only_consumer(registry).per_instance is False
    assert admin.post(url, data={"group": ""}).status_code == 303
    assert only_consumer(registry).group_id is None

    assert admin.delete(url).status_code == 200
    assert not registry.state.consumers


def test_service_without_group_can_be_added(admin: TestClient, registry: FakeUnitOfWork) -> None:
    admin.post("/admin/services", data={"name": "worker", "per_instance": "on"})

    consumer = only_consumer(registry)
    assert (consumer.group_id, consumer.per_instance) == (None, True)


def test_service_errors_show_the_list_again(admin: TestClient, registry: FakeUnitOfWork) -> None:
    seed_consumer(registry, "taken")
    stale = str(uuid4())
    cases = [
        ({"name": "taken"}, "already exists"),
        ({"name": "bad name!"}, "Name must"),
        ({"name": "fresh", "group": "not-a-uuid"}, "group is invalid"),
        ({"name": "fresh", "group": stale}, "was not found"),
    ]

    for data, message in cases:
        rejected = admin.post("/admin/services", data={**data, "per_instance": "on"})
        assert rejected.status_code == 422
        assert message in rejected.text
        assert f'value="{data["name"]}"' in rejected.text
    assert len(registry.state.consumers) == 1


def test_service_update_errors(admin: TestClient, registry: FakeUnitOfWork) -> None:
    consumer = seed_consumer(registry)
    url = f"/admin/services/{consumer.id}"

    assert admin.post(url, data={"group": "nope"}).status_code == 422
    assert admin.post(url, data={"group": str(uuid4())}).status_code == 422
    assert only_consumer(registry) == consumer


def test_missing_service_is_not_found(admin: TestClient) -> None:
    url = f"/admin/services/{uuid4()}"

    assert admin.post(url, data={}).status_code == 404
    assert admin.delete(url).status_code == 404


def test_service_names_are_escaped(admin: TestClient, registry: FakeUnitOfWork) -> None:
    seed_consumer(registry, "a", instances=("<script>x</script>",))
    rejected = admin.post("/admin/services", data={"name": "<b>x</b>"})

    page = admin.get("/admin/services").text
    assert "<script>x</script>" not in page
    assert "&lt;script&gt;" in page
    assert "<b>x</b>" not in rejected.text
    assert "&lt;b&gt;x&lt;/b&gt;" in rejected.text


def test_services_page_explains_a_disabled_shared_port(
    admin: TestClient, settings: Settings
) -> None:
    settings.gateway.shared_port = None

    page = admin.get("/admin/services").text

    assert "shared port is disabled" in page
    assert "HTTP_PROXY" not in page


def test_service_changes_from_other_sites_are_rejected(
    admin: TestClient, registry: FakeUnitOfWork
) -> None:
    consumer = seed_consumer(registry)
    headers = {"Origin": "http://evil.test"}

    assert admin.post("/admin/services", data={"name": "x"}, headers=headers).status_code == 403
    assert admin.post(f"/admin/services/{consumer.id}", headers=headers).status_code == 403
    assert admin.delete(f"/admin/services/{consumer.id}", headers=headers).status_code == 403
    assert only_consumer(registry) == consumer
