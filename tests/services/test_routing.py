from dataclasses import replace
from datetime import date

from app.services.models import CheckResult, Details, Proxy
from app.services.routing import INSTANCE_LIFETIME, Rotation, Route, load_routes
from tests.contracts.unit_of_work import make_consumer, make_group, make_proxy, save
from tests.fakes import FakeUnitOfWork


async def test_routes_contain_enabled_proxies_of_groups_with_a_port() -> None:
    uow = FakeUnitOfWork()
    served, empty, hidden = make_group("a", 8080), make_group("b", 8081), make_group("c")
    proxy = make_proxy("a.test", groups=(served, hidden))
    disabled = make_proxy("b.test", groups=(served, empty), enabled=False)
    await save(lambda: uow, served, empty, hidden, proxy, disabled)

    assert await load_routes(uow) == [Route(8080, served, (proxy,)), Route(8081, empty, ())]


def test_route_counts_working_proxies_and_paid_days() -> None:
    today = date(2026, 12, 19)
    ok, failed = CheckResult(status="ok"), CheckResult(status="failed")
    late = make_proxy("a.test", check=ok, details=Details(paid_until=date(2027, 1, 1)))
    soon = make_proxy("b.test", check=failed, details=Details(paid_until=date(2026, 12, 20)))
    expired = make_proxy("c.test", details=Details(paid_until=date(2026, 12, 17)))
    undated = make_proxy("d.test", check=ok)

    cases = [
        ((late, soon, undated), 2, 1),
        ((late, expired), 1, -2),
        ((undated,), 1, None),
        ((), 0, None),
    ]
    for proxies, working, days in cases:
        route = Route(8080, make_group(), proxies)
        assert (route.working, route.paid_days_left(today)) == (working, days)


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


def test_sticky_group_changes_its_proxy_only_after_a_failure() -> None:
    now = 0.0
    first, second, third = (make_proxy(f"{name}.test") for name in "abc")
    group = replace(make_group(), sticky=True)
    route = Route(8080, group, (first, second, third))
    rotation = Rotation(60, clock=lambda: now)

    assert [rotation.order(route) for _ in range(2)] == [[first, second, third]] * 2

    rotation.pause(first)
    assert rotation.order(route) == [second, third, first]
    now = 60.0
    assert rotation.order(route) == [second, first, third]

    failed = replace(second, check=CheckResult(status="failed"))
    assert rotation.order(Route(8080, group, (first, failed, third))) == [first, third, failed]
    assert rotation.order(route) == [first, second, third]

    assert rotation.order(Route(8080, group, (second, third))) == [second, third]
    assert rotation.order(route)[0] == second


def test_sticky_group_keeps_its_proxy_when_all_have_failed() -> None:
    first, second = make_proxy("a.test"), make_proxy("b.test")
    group = replace(make_group(), sticky=True)
    route = Route(8080, group, (first, second))
    rotation = Rotation(60)
    rotation.pause(first)
    assert rotation.order(route)[0] == second

    rotation.pause(second)
    assert rotation.order(route) == [second, first]

    rotation.resume(first)
    assert rotation.order(route) == [first, second]


def test_group_forgets_its_proxy_when_it_takes_turns_again() -> None:
    first, second = make_proxy("a.test"), make_proxy("b.test")
    group = make_group()
    turns = Route(8080, group, (first, second))
    sticky = replace(turns, group=replace(group, sticky=True))
    rotation = Rotation(60)
    rotation.pause(first)
    assert rotation.order(sticky)[0] == second
    rotation.resume(first)

    assert [rotation.order(turns)[0] for _ in range(2)] == [first, second]
    assert rotation.order(sticky)[0] == first


async def test_routes_contain_consumers_of_groups_without_a_port() -> None:
    uow = FakeUnitOfWork()
    used, unused = make_group("a"), make_group("b")
    consumer = make_consumer("parser", group_id=used.id)
    await save(lambda: uow, used, unused, consumer, make_consumer("new"))

    assert await load_routes(uow) == [Route(None, used, (), (consumer,))]


def test_instances_spread_over_the_proxies_of_a_sticky_group() -> None:
    now = 0.0
    first, second = make_proxy("a.test"), make_proxy("b.test")
    route = Route(8080, replace(make_group(), sticky=True), (first, second))
    rotation = Rotation(60, clock=lambda: now)

    def chosen(*instances: str | None) -> list[Proxy]:
        return [rotation.order(route, instance)[0] for instance in instances]

    assert chosen(None, "x-1", "x-2", "x-3", "x-1", None) == [
        first,
        first,
        second,
        first,
        first,
        first,
    ]

    # Only instances of the broken proxy move, and they stay after it recovers.
    rotation.pause(second)
    assert chosen("x-1", "x-2") == [first, first]
    rotation.resume(second)
    assert chosen("x-2", "x-4") == [first, second]

    # After a day without connections an instance gives its proxy up.
    now = INSTANCE_LIFETIME / 2
    assert chosen("x-4") == [second]
    now = INSTANCE_LIFETIME
    assert chosen("x-5", "x-4") == [first, second]
