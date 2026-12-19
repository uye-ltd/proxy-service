import asyncio
from dataclasses import replace

import pytest

from app.services.checks import check_enabled_proxies, check_proxy
from app.services.models import CheckResult, Endpoint
from app.services.ports import UnitOfWorkFactory
from app.services.proxies import ProxyDraft, get_proxy, update_proxy
from tests.contracts.unit_of_work import make_proxy, save
from tests.fakes import FakeChecker, FakeState, FakeUnitOfWork


@pytest.fixture
def factory() -> UnitOfWorkFactory:
    state = FakeState()
    return lambda: FakeUnitOfWork(state)


async def test_manual_check_works_for_a_disabled_proxy(factory: UnitOfWorkFactory) -> None:
    proxy = make_proxy(enabled=False)
    await save(factory, proxy)
    checker = FakeChecker()

    checked = await check_proxy(proxy.id, factory, checker)

    assert checked == replace(proxy, check=checker.result)
    assert await get_proxy(proxy.id, factory()) == checked


async def test_background_run_skips_disabled_proxies(factory: UnitOfWorkFactory) -> None:
    enabled = [make_proxy(f"{n}.test") for n in "abc"]
    disabled = make_proxy("d.test", enabled=False)
    await save(factory, *enabled, disabled)
    checker = FakeChecker()

    assert await check_enabled_proxies(factory, checker, 2) == 3

    assert {e.host for e in checker.checked} == {"a.test", "b.test", "c.test"}
    for proxy in enabled:
        assert (await get_proxy(proxy.id, factory())).check == checker.result
    assert (await get_proxy(disabled.id, factory())).check == CheckResult()


async def test_background_run_limits_concurrency(factory: UnitOfWorkFactory) -> None:
    await save(factory, *(make_proxy(f"{n}.test") for n in "abcde"))

    class CountingChecker:
        active = peak = 0

        async def check(self, endpoint: Endpoint) -> CheckResult:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)
            self.active -= 1
            return CheckResult(status="ok")

    checker = CountingChecker()
    await check_enabled_proxies(factory, checker, 2)

    assert checker.peak == 2


async def test_result_for_a_changed_endpoint_is_discarded(factory: UnitOfWorkFactory) -> None:
    proxy = make_proxy()
    await save(factory, proxy)

    class EditingChecker:
        async def check(self, endpoint: Endpoint) -> CheckResult:
            draft = ProxyDraft(replace(endpoint, host="new.test"))
            await update_proxy(proxy.id, draft, factory(), keep_password=True)
            return CheckResult(status="failed")

    checked = await check_proxy(proxy.id, factory, EditingChecker())

    assert checked.endpoint.host == "new.test"
    assert checked.check == CheckResult()
