import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import main, worker
from app.config import CheckSettings, PostgresOrmSettings, Settings
from app.container import AppContainer
from app.infra.storage.base import StorageManager
from app.main import create_app
from app.worker import run_checks
from tests.fakes import FakeChecker, make_handle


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
def test_lifespan_runs_the_worker_only_with_a_database(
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
    fake_backends.return_value = make_handle(object(), close=close)
    orm = PostgresOrmSettings(dsn=SecretStr("postgresql+psycopg://localhost"))
    settings = Settings(
        environment="test",
        encryption_key=SecretStr("ab" * 32),
        check=CheckSettings(enabled=enabled),
        postgres_orm=orm if with_database else None,
    )

    with TestClient(create_app(settings), base_url="http://localhost") as client:
        client.get("/live")

    worker_events = ["started", "stopped"] if enabled and with_database else []
    assert events == worker_events + (["closed"] if with_database else [])
