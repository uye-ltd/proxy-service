import asyncio

import structlog

from app.container import AppContainer
from app.services.checks import check_enabled_proxies

logger = structlog.get_logger()


async def run_checks(container: AppContainer) -> None:
    """Check enabled proxies periodically until cancelled; a failed run is retried later."""
    settings = container.settings.check
    while True:
        try:
            factory = await container.unit_of_work_factory()
            checked = await check_enabled_proxies(factory, container.checker, settings.concurrency)
            logger.info("proxy_checks_completed", checked=checked)
        except Exception:
            logger.exception("proxy_checks_failed")
        await asyncio.sleep(settings.interval)
