from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Final, final
from uuid import UUID

from fastapi import Depends, Request

from app.services.consumers import ConsumerDraft
from app.services.errors import InvalidInputError
from app.services.groups import GroupDraft
from app.services.models import Details, Proxy
from app.services.proxies import ProxyDraft
from app.services.proxy_import import make_endpoint

# A group form has one checkbox per proxy.
MAX_FIELDS: Final[int] = 20_000


@final
@dataclass(frozen=True, slots=True)
class FormValues:
    """Hold submitted or stored values that a template can show again."""

    texts: Mapping[str, str] = field(default_factory=dict)
    selected: frozenset[str] = frozenset()

    def text(self, name: str) -> str:
        """Return a trimmed value, or an empty string."""
        return self.texts.get(name, "").strip()

    def optional(self, name: str) -> str | None:
        """Return a trimmed value, or nothing when it is blank."""
        return self.text(name) or None

    def port(self) -> int | None:
        """Return the gateway port, or nothing when it is blank."""
        value = self.optional("port")
        if value is None:
            return None
        if not value.isdecimal():
            raise InvalidInputError("Gateway port must be a number")
        return int(value)

    def checked(self, name: str) -> bool:
        """Report whether a checkbox was selected."""
        return name in self.texts

    def group(self) -> GroupDraft:
        """Build the editable attributes of a group."""
        return GroupDraft(self.text("name"), self.port(), self.checked("sticky"))

    def consumer(self) -> ConsumerDraft:
        """Build the editable attributes of a service; a blank group means none."""
        value = self.optional("group")
        try:
            group_id = UUID(value) if value else None
        except ValueError as exc:
            raise InvalidInputError("The selected group is invalid") from exc
        return ConsumerDraft(group_id, self.checked("per_instance"))

    def ids(self) -> frozenset[UUID]:
        """Return the selected item IDs."""
        try:
            return frozenset(UUID(value) for value in self.selected)
        except ValueError as exc:
            raise InvalidInputError("The selection contains an invalid item") from exc

    def details(self) -> Details:
        """Build descriptive attributes."""
        paid_until = self.optional("paid_until")
        try:
            paid = date.fromisoformat(paid_until) if paid_until else None
        except ValueError as exc:
            raise InvalidInputError("Paid until must be a date") from exc
        return Details(
            name=self.optional("name"),
            comment=self.optional("comment"),
            country=self.text("country").upper() or None,
            provider=self.optional("provider"),
            paid_until=paid,
        )

    def draft(self) -> ProxyDraft:
        """Build a proxy draft; the password is taken exactly as entered."""
        return ProxyDraft(
            endpoint=make_endpoint(
                self.text("scheme"),
                self.text("host"),
                self.text("port"),
                self.optional("username"),
                self.texts.get("password"),
            ),
            details=self.details(),
            enabled=self.checked("enabled"),
            group_ids=self.ids(),
        )

    @classmethod
    def of(cls, proxy: Proxy) -> FormValues:
        """Fill a form from a stored proxy, without its password."""
        endpoint, details = proxy.endpoint, proxy.details
        values = {
            "scheme": endpoint.scheme,
            "host": endpoint.host,
            "port": str(endpoint.port),
            "username": endpoint.username,
            "name": details.name,
            "comment": details.comment,
            "country": details.country,
            "provider": details.provider,
            "paid_until": details.paid_until.isoformat() if details.paid_until else None,
            "enabled": "on" if proxy.enabled else None,
        }
        texts = {name: value for name, value in values.items() if value is not None}
        return cls(texts, frozenset(str(group.id) for group in proxy.groups))


async def read_form(request: Request) -> FormValues:
    """Read the submitted form; FastAPI validation would echo passwords in its errors."""
    async with request.form(max_fields=MAX_FIELDS, max_files=0) as form:
        items = [(name, value) for name, value in form.multi_items() if isinstance(value, str)]
    return FormValues(
        {name: value for name, value in items if name != "selected"},
        frozenset(value for name, value in items if name == "selected"),
    )


SubmittedForm = Annotated[FormValues, Depends(read_form)]
