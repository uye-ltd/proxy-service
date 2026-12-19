from datetime import date, datetime
from typing import Self
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.api.dependencies.registry import Registry
from app.api.errors import problem_responses
from app.services.groups import list_groups, list_served_proxies
from app.services.models import CheckStatus, GroupSummary, Proxy, Scheme


def forbid_caching(response: Response) -> None:
    """Keep responses that contain credentials out of shared and browser caches."""
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/groups", tags=["groups"], dependencies=[Depends(forbid_caching)])


class GroupResponse(BaseModel):
    """Represent a group and the number of proxies it serves."""

    slug: str
    name: str
    proxies: int = Field(description="Number of enabled proxies")

    @classmethod
    def of(cls, summary: GroupSummary) -> Self:
        """Map a service summary."""
        return cls(slug=summary.group.slug, name=summary.group.name, proxies=summary.enabled)


class ProxyResponse(BaseModel):
    """Represent a proxy with its credentials and latest check result."""

    id: UUID
    url: str = Field(description="Connection URL with percent-encoded credentials")
    scheme: Scheme
    host: str
    port: int
    username: str | None
    password: str | None
    name: str | None
    country: str | None = Field(description="Two-letter country code entered by an administrator")
    provider: str | None
    paid_until: date | None
    status: CheckStatus = Field(description="Latest check result; failed proxies are also listed")
    checked_at: datetime | None
    latency_ms: int | None
    external_ip: str | None

    @classmethod
    def of(cls, proxy: Proxy) -> Self:
        """Map a service proxy."""
        endpoint, details, check = proxy.endpoint, proxy.details, proxy.check
        return cls(
            id=proxy.id,
            url=endpoint.url,
            scheme=endpoint.scheme,
            host=endpoint.host,
            port=endpoint.port,
            username=endpoint.username,
            password=endpoint.password,
            name=details.name,
            country=details.country,
            provider=details.provider,
            paid_until=details.paid_until,
            status=check.status,
            checked_at=check.checked_at,
            latency_ms=check.latency_ms,
            external_ip=check.external_ip,
        )


@router.get("")
async def list_all(unit_of_work: Registry) -> list[GroupResponse]:
    """List proxy groups."""
    return [GroupResponse.of(summary) for summary in await list_groups(unit_of_work)]


@router.get("/{slug}/proxies", responses=problem_responses(404))
async def list_proxies(slug: str, unit_of_work: Registry) -> list[ProxyResponse]:
    """List the enabled proxies of a group, including those that failed the latest check."""
    return [ProxyResponse.of(proxy) for proxy in await list_served_proxies(slug, unit_of_work)]
