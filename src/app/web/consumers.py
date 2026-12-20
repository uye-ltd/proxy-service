from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse

from app.api.dependencies.registry import Registry
from app.services.consumers import create_consumer, delete_consumer, list_consumers, update_consumer
from app.services.errors import ConflictError, InvalidInputError
from app.services.groups import GroupNotFoundError, list_groups
from app.services.ports import UnitOfWork
from app.web.forms import FormValues, SubmittedForm
from app.web.rendering import PageRoute, line_order, render

router = APIRouter(prefix="/services", route_class=PageRoute)


async def consumer_list(
    request: Request,
    unit_of_work: UnitOfWork,
    values: FormValues | None = None,
    error: str | None = None,
) -> Response:
    """Render all services, unassigned ones first, with the form that adds one."""
    consumers = await list_consumers(unit_of_work)
    groups = await list_groups(unit_of_work)
    return render(
        request,
        "consumers.html",
        422 if error else 200,
        consumers=sorted(consumers, key=lambda item: (item.group_id is not None, item.name)),
        groups=sorted(groups, key=lambda summary: line_order(summary.group)),
        values=values or FormValues(),
        error=error,
    )


@router.get("")
async def index(request: Request, unit_of_work: Registry) -> Response:
    """Show all services."""
    return await consumer_list(request, unit_of_work)


@router.post("")
async def create(request: Request, unit_of_work: Registry, form: SubmittedForm) -> Response:
    """Add a service, or show the list again with an error."""
    try:
        await create_consumer(form.text("name"), form.consumer(), unit_of_work)
    except (InvalidInputError, ConflictError, GroupNotFoundError) as exc:
        return await consumer_list(request, unit_of_work, form, str(exc))
    return RedirectResponse("/admin/services", status_code=303)


@router.post("/{consumer_id}")
async def update(
    request: Request,
    consumer_id: UUID,
    unit_of_work: Registry,
    form: SubmittedForm,
) -> Response:
    """Save the group and the proxy sharing of a service."""
    try:
        await update_consumer(consumer_id, form.consumer(), unit_of_work)
    except (InvalidInputError, GroupNotFoundError) as exc:
        return await consumer_list(request, unit_of_work, error=str(exc))
    return RedirectResponse("/admin/services", status_code=303)


@router.delete("/{consumer_id}")
async def delete(consumer_id: UUID, unit_of_work: Registry) -> Response:
    """Delete a service; the empty response removes its table row."""
    await delete_consumer(consumer_id, unit_of_work)
    return Response()
