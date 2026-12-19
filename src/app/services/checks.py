import asyncio
from uuid import UUID

from app.services.models import Proxy, ProxyFilter
from app.services.ports import ProxyChecker, UnitOfWorkFactory
from app.services.proxies import find_proxies, get_proxy, require_proxy


async def check_proxy(
    proxy_id: UUID,
    unit_of_work_factory: UnitOfWorkFactory,
    checker: ProxyChecker,
) -> Proxy:
    """Check one proxy, enabled or not, and return its stored state."""
    proxy = await get_proxy(proxy_id, unit_of_work_factory())
    # No transaction is open during the network request.
    result = await checker.check(proxy.endpoint)

    async with unit_of_work_factory() as unit_of_work:
        await unit_of_work.proxies.record_check(proxy.id, proxy.connection_version, result)
        current = await require_proxy(proxy.id, unit_of_work)
        await unit_of_work.commit()
    return current


async def check_enabled_proxies(
    unit_of_work_factory: UnitOfWorkFactory,
    checker: ProxyChecker,
    concurrency: int,
) -> int:
    """Check every enabled proxy and return how many were checked."""
    proxies = await find_proxies(ProxyFilter(enabled=True), unit_of_work_factory())
    slots = asyncio.Semaphore(concurrency)
    # Results are saved one at a time, so a check run occupies a single database connection.
    saving = asyncio.Lock()

    async def check(proxy: Proxy) -> None:
        async with slots:
            result = await checker.check(proxy.endpoint)
        async with saving, unit_of_work_factory() as unit_of_work:
            await unit_of_work.proxies.record_check(proxy.id, proxy.connection_version, result)
            await unit_of_work.commit()

    async with asyncio.TaskGroup() as tasks:
        for proxy in proxies:
            tasks.create_task(check(proxy))
    return len(proxies)
