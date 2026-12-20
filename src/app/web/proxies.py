from collections.abc import Iterable
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse

from app.api.dependencies.registry import Checker, Registry, RegistryFactory
from app.services.checks import check_proxy
from app.services.errors import ConflictError, InvalidInputError
from app.services.groups import list_groups
from app.services.models import STATUSES, Group, Proxy, ProxyFilter
from app.services.ports import UnitOfWork
from app.services.proxies import (
    create_proxy,
    delete_proxy,
    find_proxies,
    get_proxy,
    set_proxy_enabled,
    update_proxy,
)
from app.services.proxy_import import ImportReport, import_proxies
from app.web.forms import FormValues, SubmittedForm
from app.web.rendering import PageRoute, line_order, render

router = APIRouter(prefix="/proxies", route_class=PageRoute)


def parse_id(value: str) -> UUID | None:
    """Read a group ID from a filter and ignore anything else."""
    try:
        return UUID(value)
    except ValueError:
        return None


def line_of(proxy: Proxy, group_id: UUID | None) -> Group | None:
    """Choose the group to list a proxy under: the given one, or else its first."""
    first = next(iter(proxy.groups), None)
    return next((group for group in proxy.groups if group.id == group_id), first)


def by_line(
    proxies: Iterable[Proxy],
    group_id: UUID | None = None,
) -> list[tuple[Group | None, list[Proxy]]]:
    """List each proxy once, under one of its groups."""
    lines: dict[Group | None, list[Proxy]] = {}
    for proxy in proxies:
        lines.setdefault(line_of(proxy, group_id), []).append(proxy)
    return sorted(lines.items(), key=lambda item: line_order(item[0]))


@router.get("")
async def index(
    request: Request,
    unit_of_work: Registry,
    search: str = "",
    group: str = "",
    status: str = "",
) -> Response:
    """Show proxies that match the filters."""
    criteria = ProxyFilter(
        search=search.strip() or None,
        group_id=parse_id(group),
        status=status if status in STATUSES else None,
    )
    proxies = await find_proxies(criteria, unit_of_work)
    return render(
        request,
        "proxies.html",
        count=len(proxies),
        lines=by_line(proxies, criteria.group_id),
        groups=await list_groups(unit_of_work),
        criteria=criteria,
        filtered=criteria != ProxyFilter(),
    )


async def proxy_form(  # noqa: PLR0913 - every argument is a part of the page
    request: Request,
    unit_of_work: UnitOfWork,
    values: FormValues,
    *,
    proxy_id: UUID | None = None,
    has_password: bool = False,
    error: str | None = None,
) -> Response:
    """Render the form of a new or stored proxy."""
    return render(
        request,
        "proxy_form.html",
        422 if error else 200,
        values=values,
        groups=await list_groups(unit_of_work),
        proxy_id=proxy_id,
        has_password=has_password,
        error=error,
    )


@router.get("/new")
async def new(request: Request, unit_of_work: Registry) -> Response:
    """Show an empty proxy form."""
    values = FormValues({"scheme": "http", "enabled": "on"})
    return await proxy_form(request, unit_of_work, values)


@router.post("")
async def create(request: Request, unit_of_work: Registry, form: SubmittedForm) -> Response:
    """Add a proxy, or show the form again with an error."""
    try:
        await create_proxy(form.draft(), unit_of_work)
    except (InvalidInputError, ConflictError) as exc:
        return await proxy_form(request, unit_of_work, form, error=str(exc))
    return RedirectResponse("/admin/proxies", status_code=303)


async def import_form(
    request: Request,
    unit_of_work: UnitOfWork,
    values: FormValues,
    *,
    report: ImportReport | None = None,
    error: str | None = None,
) -> Response:
    """Render the import form, optionally with the outcome of an import."""
    return render(
        request,
        "import.html",
        422 if error else 200,
        values=values,
        groups=await list_groups(unit_of_work),
        report=report,
        error=error,
    )


@router.get("/import")
async def import_page(request: Request, unit_of_work: Registry) -> Response:
    """Show an empty import form."""
    return await import_form(request, unit_of_work, FormValues({"scheme": "http"}))


@router.post("/import")
async def import_lines(request: Request, unit_of_work: Registry, form: SubmittedForm) -> Response:
    """Import pasted lines and report the outcome of each one."""
    try:
        report = await import_proxies(
            form.texts.get("lines", ""),
            form.text("scheme"),
            form.details(),
            form.ids(),
            unit_of_work,
        )
    except (InvalidInputError, ConflictError) as exc:
        return await import_form(request, unit_of_work, form, error=str(exc))
    return await import_form(request, unit_of_work, form, report=report)


@router.get("/{proxy_id}")
async def edit(request: Request, proxy_id: UUID, unit_of_work: Registry) -> Response:
    """Show the form of a stored proxy."""
    proxy = await get_proxy(proxy_id, unit_of_work)
    return await proxy_form(
        request,
        unit_of_work,
        FormValues.of(proxy),
        proxy_id=proxy_id,
        has_password=proxy.endpoint.password is not None,
    )


@router.post("/{proxy_id}")
async def update(
    request: Request,
    proxy_id: UUID,
    unit_of_work: Registry,
    form: SubmittedForm,
) -> Response:
    """Save a proxy; a blank password keeps the stored one unless its removal is requested."""
    keep = not form.texts.get("password") and "clear_password" not in form.texts
    try:
        await update_proxy(proxy_id, form.draft(), unit_of_work, keep_password=keep)
    except (InvalidInputError, ConflictError) as exc:
        proxy = await get_proxy(proxy_id, unit_of_work)
        return await proxy_form(
            request,
            unit_of_work,
            form,
            proxy_id=proxy_id,
            has_password=proxy.endpoint.password is not None,
            error=str(exc),
        )
    return RedirectResponse("/admin/proxies", status_code=303)


@router.post("/{proxy_id}/enabled")
async def toggle(
    request: Request,
    proxy_id: UUID,
    unit_of_work: Registry,
    form: SubmittedForm,
    line: str = "",
) -> Response:
    """Turn a proxy on or off and return its table row."""
    enabled = form.text("enabled") == "true"
    proxy = await set_proxy_enabled(proxy_id, unit_of_work, enabled=enabled)
    return render(request, "proxy_row.html", proxy=proxy, line=line_of(proxy, parse_id(line)))


@router.post("/{proxy_id}/check")
async def check(
    request: Request,
    proxy_id: UUID,
    factory: RegistryFactory,
    checker: Checker,
    line: str = "",
) -> Response:
    """Check a proxy now and return its table row."""
    proxy = await check_proxy(proxy_id, factory, checker)
    return render(request, "proxy_row.html", proxy=proxy, line=line_of(proxy, parse_id(line)))


@router.delete("/{proxy_id}")
async def delete(proxy_id: UUID, unit_of_work: Registry) -> Response:
    """Delete a proxy; the empty response removes its table row."""
    await delete_proxy(proxy_id, unit_of_work)
    return Response()
