from collections.abc import Callable, Coroutine, Mapping
from datetime import UTC, date, datetime, timedelta
from http import HTTPStatus
from importlib.metadata import version
from pathlib import Path
from typing import Any, Final, Literal, override

from fastapi import HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.templating import Jinja2Templates

from app.api.dependencies.container import get_container
from app.api.errors import status_for_error
from app.services.errors import ServiceError
from app.services.models import GATEWAY_PORTS, CheckError, Group

type PaidState = Literal["expired", "soon", "fine"]

PAGE_HEADERS: Final[Mapping[str, str]] = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
        "frame-ancestors 'none'"
    ),
    # With no-referrer, browsers send "Origin: null" in form posts and the origin check fails.
    "Referrer-Policy": "same-origin",
}

SOON: Final[timedelta] = timedelta(days=7)

# Matches the .line-1 to .line-8 colors in static/admin.css.
LINE_COLORS: Final[int] = 8

ERROR_LABELS: Final[Mapping[CheckError, str]] = {
    "timeout": "Timed out",
    "proxy": "Refused by proxy",
    "connection": "No connection",
    "response": "Unexpected response",
}


def paid_state(paid_until: date) -> PaidState:
    """Classify a payment date relative to today in UTC."""
    today = datetime.now(UTC).date()
    if paid_until < today:
        return "expired"
    return "soon" if paid_until <= today + SOON else "fine"


def line_class(port: int | None) -> str:
    """Choose the CSS class that colors a group as a metro line."""
    if port is None:
        return "line-none"
    return f"line-{(port - GATEWAY_PORTS[0]) % LINE_COLORS + 1}"


def line_order(group: Group | None) -> tuple[bool, bool, int, str]:
    """Sort groups by gateway port, then those without a port, then the absence of a group."""
    if group is None:
        return True, True, 0, ""
    return False, group.port is None, group.port or 0, group.name


templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(
    paid_state=paid_state,
    line_class=line_class,
    error_labels=ERROR_LABELS,
    version=version("proxy-service"),
)


def render(request: Request, template: str, status: int = 200, **context: object) -> Response:
    """Render a template with the headers that protect admin pages."""
    gateway = get_container(request).settings.gateway
    return templates.TemplateResponse(
        request,
        template,
        {"gateway_host": gateway.public_host, "shared_port": gateway.shared_port, **context},
        status_code=status,
        headers=dict(PAGE_HEADERS),
    )


class PageRoute(APIRoute):
    """Show errors as pages; HTMX requests keep the problem details that the script displays."""

    @override
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the handler with error rendering."""
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except (HTTPException, RequestValidationError, ServiceError) as exc:
                if "HX-Request" in request.headers:
                    raise
                match exc:
                    case HTTPException():
                        status, detail = exc.status_code, str(exc.detail)
                    case ServiceError():
                        status, detail = status_for_error(exc), str(exc)
                    case _:
                        status, detail = 404, "This address does not lead to a page."
                title = HTTPStatus(status).phrase.capitalize()
                return render(request, "error.html", status, title=title, detail=detail)

        return handle
