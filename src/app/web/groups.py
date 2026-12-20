from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse

from app.api.dependencies.registry import Registry
from app.services.errors import ConflictError, InvalidInputError
from app.services.groups import (
    create_group,
    delete_group,
    get_group,
    list_groups,
    next_free_port,
    update_group,
)
from app.services.models import Group, ProxyFilter
from app.services.ports import UnitOfWork
from app.services.proxies import find_proxies
from app.web.forms import FormValues, SubmittedForm
from app.web.rendering import PageRoute, line_order, render

router = APIRouter(prefix="/groups", route_class=PageRoute)


async def group_list(
    request: Request,
    unit_of_work: UnitOfWork,
    values: FormValues | None = None,
    error: str | None = None,
) -> Response:
    """Render all groups with the form that adds one."""
    groups = await list_groups(unit_of_work)
    if values is None:
        port = next_free_port(summary.group for summary in groups)
        values = FormValues({"port": str(port)} if port is not None else {})
    return render(
        request,
        "groups.html",
        422 if error else 200,
        groups=sorted(groups, key=lambda summary: line_order(summary.group)),
        values=values,
        error=error,
    )


async def group_form(
    request: Request,
    unit_of_work: UnitOfWork,
    group: Group,
    values: FormValues,
    error: str | None = None,
) -> Response:
    """Render the settings and members of a group."""
    return render(
        request,
        "group_form.html",
        422 if error else 200,
        group=group,
        proxies=await find_proxies(ProxyFilter(), unit_of_work),
        values=values,
        error=error,
    )


@router.get("")
async def index(request: Request, unit_of_work: Registry) -> Response:
    """Show all groups."""
    return await group_list(request, unit_of_work)


@router.post("")
async def create(request: Request, unit_of_work: Registry, form: SubmittedForm) -> Response:
    """Add a group and open it, or show the list again with an error."""
    try:
        group = await create_group(form.text("slug"), form.group(), unit_of_work)
    except (InvalidInputError, ConflictError) as exc:
        return await group_list(request, unit_of_work, form, str(exc))
    return RedirectResponse(f"/admin/groups/{group.id}", status_code=303)


@router.get("/{group_id}")
async def edit(request: Request, group_id: UUID, unit_of_work: Registry) -> Response:
    """Show the settings and members of a group."""
    group = await get_group(group_id, unit_of_work)
    members = await find_proxies(ProxyFilter(group_id=group_id), unit_of_work)
    texts = {"name": group.name, "port": str(group.port or "")}
    if group.sticky:
        texts["sticky"] = "on"
    values = FormValues(texts, frozenset(str(proxy.id) for proxy in members))
    return await group_form(request, unit_of_work, group, values)


@router.post("/{group_id}")
async def update(
    request: Request,
    group_id: UUID,
    unit_of_work: Registry,
    form: SubmittedForm,
) -> Response:
    """Save the settings and members of a group."""
    try:
        await update_group(group_id, form.group(), form.ids(), unit_of_work)
    except (InvalidInputError, ConflictError) as exc:
        group = await get_group(group_id, unit_of_work)
        return await group_form(request, unit_of_work, group, form, str(exc))
    return RedirectResponse("/admin/groups", status_code=303)


@router.delete("/{group_id}")
async def delete(group_id: UUID, unit_of_work: Registry) -> Response:
    """Delete a group; the empty response removes its table row."""
    await delete_group(group_id, unit_of_work)
    return Response()
