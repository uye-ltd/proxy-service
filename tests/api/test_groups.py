import asyncio
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.services.models import CheckResult, Details
from tests.contracts.unit_of_work import make_group, make_proxy, save
from tests.fakes import FakeUnitOfWork


def test_without_database_returns_503(client: TestClient) -> None:
    response = client.get("/api/v1/groups")

    assert response.status_code == 503
    assert response.json()["detail"] == "postgres_orm is not configured"


def test_groups_count_served_proxies(client: TestClient, registry: FakeUnitOfWork) -> None:
    group = make_group()
    served, disabled = (
        make_proxy("a.test", groups=(group,)),
        make_proxy("b.test", groups=(group,), enabled=False),
    )
    asyncio.run(save(lambda: registry, group, served, disabled))

    response = client.get("/api/v1/groups")

    assert response.json() == [{"slug": "main", "name": "Main", "proxies": 1}]
    assert response.headers["Cache-Control"] == "no-store"


def test_group_proxies_include_credentials_and_status(
    client: TestClient, registry: FakeUnitOfWork
) -> None:
    group = make_group()
    proxy = make_proxy(
        groups=(group,),
        details=Details("Name", "internal comment", "DE", "Provider", date(2027, 1, 31)),
        check=CheckResult(status="failed", error="timeout"),
    )
    disabled = make_proxy("b.test", groups=(group,), enabled=False)
    asyncio.run(save(lambda: registry, group, proxy, disabled))

    response = client.get("/api/v1/groups/main/proxies")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == [
        {
            "id": str(proxy.id),
            "url": "http://user:s3cret@proxy.test:8080",
            "scheme": "http",
            "host": "proxy.test",
            "port": 8080,
            "username": "user",
            "password": "s3cret",
            "name": "Name",
            "country": "DE",
            "provider": "Provider",
            "paid_until": "2027-01-31",
            "status": "failed",
            "checked_at": None,
            "latency_ms": None,
            "external_ip": None,
        }
    ]


@pytest.mark.usefixtures("registry")
def test_unknown_group_is_problem_404(client: TestClient) -> None:
    response = client.get("/api/v1/groups/absent/proxies")

    assert response.status_code == 404
    assert response.headers["Content-Type"] == "application/problem+json"
    assert response.json()["detail"] == "Group absent was not found"
