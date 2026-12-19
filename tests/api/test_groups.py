import asyncio

from fastapi.testclient import TestClient

from tests.contracts.unit_of_work import make_group, make_proxy, save
from tests.fakes import FakeUnitOfWork


def test_without_database_returns_503(client: TestClient) -> None:
    response = client.get("/api/v1/groups")

    assert response.status_code == 503
    assert response.json()["detail"] == "postgres_orm is not configured"


def test_groups_show_the_gateway_address_without_credentials(
    client: TestClient, registry: FakeUnitOfWork
) -> None:
    group, closed = make_group(port=8080), make_group("other")
    served = make_proxy("a.test", groups=(group,))
    disabled = make_proxy("b.test", groups=(group,), enabled=False)
    asyncio.run(save(lambda: registry, group, closed, served, disabled))

    response = client.get("/api/v1/groups")

    assert response.json() == [
        {"slug": "main", "name": "Main", "proxies": 1, "gateway": "http://proxy-service:8080"},
        {"slug": "other", "name": "Other", "proxies": 0, "gateway": None},
    ]
    assert client.get("/api/v1/groups/main/proxies").status_code == 404
