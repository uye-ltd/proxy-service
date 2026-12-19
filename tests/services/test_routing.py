from app.services.models import CheckResult
from app.services.routing import Rotation, Route, load_routes
from tests.contracts.unit_of_work import make_group, make_proxy, save
from tests.fakes import FakeUnitOfWork


async def test_routes_contain_enabled_proxies_of_groups_with_a_port() -> None:
    uow = FakeUnitOfWork()
    served, empty, hidden = make_group("a", 8080), make_group("b", 8081), make_group("c")
    proxy = make_proxy("a.test", groups=(served, hidden))
    disabled = make_proxy("b.test", groups=(served, empty), enabled=False)
    await save(lambda: uow, served, empty, hidden, proxy, disabled)

    assert await load_routes(uow) == [Route(8080, served, (proxy,)), Route(8081, empty, ())]


def test_proxies_take_turns_and_failed_ones_come_last() -> None:
    failed = make_proxy("failed.test", check=CheckResult(status="failed"))
    first, second = make_proxy("a.test"), make_proxy("b.test")
    route = Route(8080, make_group(), (failed, first, second))
    rotation = Rotation(60)

    assert [rotation.order(route) for _ in range(3)] == [
        [first, second, failed],
        [second, first, failed],
        [first, second, failed],
    ]


def test_paused_proxy_returns_after_the_cooldown_success_or_edit() -> None:
    now = 0.0
    first, second = make_proxy("a.test"), make_proxy("b.test")
    route = Route(8080, make_group(), (first, second))
    rotation = Rotation(60, clock=lambda: now)

    rotation.pause(first)
    assert [rotation.order(route)[0] for _ in range(2)] == [second, second]
    now = 60.0
    assert rotation.order(route)[0] == first

    now = 100.0
    rotation.pause(second)
    edited = make_proxy("b.test", id=second.id, connection_version=2)
    assert rotation.order(Route(8080, route.group, (first, edited)))[0] == edited
    rotation.order(route)
    rotation.resume(second)
    assert rotation.order(route)[0] == second
