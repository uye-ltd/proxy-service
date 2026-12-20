import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime

import structlog

from app.container import AppContainer
from app.core.metrics import GROUP_PAID_DAYS_LEFT, GROUP_WORKING_PROXIES
from app.infra.gateway.server import Gateway
from app.services.checks import check_enabled_proxies
from app.services.consumers import Sightings, record_seen
from app.services.ports import UnitOfWorkFactory
from app.services.routing import Route, load_routes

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


def record_groups(routes: Iterable[Route]) -> None:
    """Replace the metrics of all served groups, so removed groups disappear."""
    today = datetime.now(UTC).date()
    GROUP_WORKING_PROXIES.clear()
    GROUP_PAID_DAYS_LEFT.clear()
    for route in routes:
        slug = route.group.slug
        GROUP_WORKING_PROXIES.labels(group=slug).set(route.working)
        days = route.paid_days_left(today)
        if days is not None:
            GROUP_PAID_DAYS_LEFT.labels(group=slug).set(days)


async def save_sightings(sightings: Sightings, factory: UnitOfWorkFactory) -> None:
    """Store the containers that connected; a failed attempt is repeated later."""
    seen = sightings.take()
    if not seen:
        return
    try:
        await record_seen(seen, datetime.now(UTC), factory())
    except Exception:
        sightings.restore(seen)
        raise


async def run_gateway(container: AppContainer) -> None:
    """Serve proxy groups until cancelled; without a database the last known routes stay."""
    settings = container.settings.gateway
    gateway = Gateway(settings)
    failing = False
    try:
        while True:
            try:
                factory = await container.unit_of_work_factory()
                routes = await load_routes(factory())
                record_groups(routes)
                await gateway.apply(routes)
                await save_sightings(gateway.sightings, factory)
                failing = False
            except Exception:
                # A long outage is logged once, not after every interval.
                if not failing:
                    logger.exception("gateway_refresh_failed")
                failing = True
            await asyncio.sleep(settings.refresh_interval)
    finally:
        await gateway.close()
