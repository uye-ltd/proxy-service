import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from pydantic import SecretStr

from app import main, worker
from app.config import CheckSettings, GatewaySettings, PostgresOrmSettings, Settings
from app.container import AppContainer
from app.infra.gateway.server import Gateway
from app.infra.storage.base import StorageManager
from app.main import create_app
from app.services.consumers import Sightings
from app.services.models import CheckResult, Details
from app.services.routing import Route
from app.worker import record_groups, run_checks, run_gateway, save_sightings
from tests.contracts.unit_of_work import make_group, make_proxy
from tests.fakes import FakeChecker, FakeUnitOfWork, make_handle


async def test_failed_run_does_not_stop_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    finished = asyncio.Event()

    async def check(*_: object) -> int:
        if runs.await_count == 1:
            raise ConnectionError("database is down")
        finished.set()
        return 1

    runs = AsyncMock(side_effect=check)
    monkeypatch.setattr(worker, "check_enabled_proxies", runs)
    monkeypatch.setattr(AppContainer, "unit_of_work_factory", AsyncMock())
    settings = Settings(environment="test", check=CheckSettings(interval=0.001))

    task = asyncio.create_task(run_checks(AppContainer(settings, StorageManager(), FakeChecker())))
    await finished.wait()
    await main.cancel(task)

    assert task.cancelled()
    assert runs.await_count >= 2


@pytest.mark.parametrize(("enabled", "with_database"), [(True, True), (False, True), (True, False)])
def test_lifespan_runs_the_workers_only_with_a_database(
    monkeypatch: pytest.MonkeyPatch,
    fake_backends: AsyncMock,
    *,
    enabled: bool,
    with_database: bool,
) -> None:
    events: list[str] = []

    async def record(_: AppContainer) -> None:
        events.append("started")
        try:
            await asyncio.Event().wait()
        finally:
            events.append("stopped")

    async def close() -> None:
        events.append("closed")

    monkeypatch.setattr(main, "run_checks", record)
    monkeypatch.setattr(main, "run_gateway", record)
    fake_backends.return_value = make_handle(object(), close=close)
    orm = PostgresOrmSettings(dsn=SecretStr("postgresql+psycopg://localhost"))
    settings = Settings(
        environment="test",
        encryption_key=SecretStr("ab" * 32),
        check=CheckSettings(enabled=enabled),
        gateway=GatewaySettings(enabled=enabled),
        postgres_orm=orm if with_database else None,
    )

    with TestClient(create_app(settings), base_url="http://localhost") as client:
        client.get("/live")

    worker_events = (
        ["started", "started", "stopped", "stopped"] if enabled and with_database else []
    )
    assert events == worker_events + (["closed"] if with_database else [])


async def test_gateway_keeps_its_routes_during_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    recovered = asyncio.Event()
    log = MagicMock()
    apply, close = AsyncMock(), AsyncMock()

    async def load(*_: object) -> list[object]:
        if loads.await_count in {2, 3}:
            raise ConnectionError("database is down")
        if loads.await_count == 4:
            recovered.set()
        return []

    loads = AsyncMock(side_effect=load)
    monkeypatch.setattr(worker, "load_routes", loads)
    monkeypatch.setattr(worker, "logger", log)
    monkeypatch.setattr(AppContainer, "unit_of_work_factory", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(Gateway, "apply", apply)
    monkeypatch.setattr(Gateway, "close", close)
    settings = Settings(environment="test", gateway=GatewaySettings(refresh_interval=0.001))

    task = asyncio.create_task(run_gateway(AppContainer(settings, StorageManager(), FakeChecker())))
    await recovered.wait()
    await main.cancel(task)

    assert apply.await_count == loads.await_count - 2
    log.exception.assert_called_once_with("gateway_refresh_failed")
    close.assert_awaited_once_with()


def test_group_metrics_follow_the_served_groups() -> None:
    def sample(name: str, group: str) -> float | None:
        return REGISTRY.get_sample_value(f"app_group_{name}", {"group": group})

    details = Details(paid_until=datetime.now(UTC).date() + timedelta(days=30))
    proxy = make_proxy(check=CheckResult(status="ok"), details=details)
    paid, empty = make_group("paid", 8080), make_group("empty", 8081)

    record_groups([Route(8080, paid, (proxy,)), Route(8081, empty, ())])
    assert sample("working_proxies", "paid") == 1
    # The day may change between the two readings of the clock.
    assert sample("paid_days_left", "paid") in {29, 30}
    assert sample("working_proxies", "empty") == 0
    assert sample("paid_days_left", "empty") is None

    record_groups([])
    assert sample("working_proxies", "paid") is None
    assert sample("paid_days_left", "paid") is None


async def test_unsaved_sightings_are_stored_by_the_next_attempt() -> None:
    uow = FakeUnitOfWork()
    factory = MagicMock(side_effect=[ConnectionError("database is down"), uow])
    sightings = Sightings()
    sightings.note("api", "api-1")

    with pytest.raises(ConnectionError):
        await save_sightings(sightings, factory)
    await save_sightings(sightings, factory)
    await save_sightings(sightings, factory)

    assert factory.call_count == 2
    async with uow:
        (stored,) = await uow.consumers.find_all()
    assert (stored.name, stored.instances) == ("api", ("api-1",))
