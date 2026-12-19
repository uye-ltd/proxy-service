from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.dependencies.config import Config
from app.api.dependencies.registry import Registry
from app.services.groups import list_groups

router = APIRouter(prefix="/groups", tags=["groups"])


class GroupResponse(BaseModel):
    """Represent a group and its gateway address."""

    slug: str
    name: str
    proxies: int = Field(description="Number of enabled proxies")
    gateway: str | None = Field(description="Proxy URL for consumers; null without a gateway port")


@router.get("")
async def list_all(unit_of_work: Registry, config: Config) -> list[GroupResponse]:
    """List proxy groups with their gateway addresses."""
    host = config.gateway.public_host
    return [
        GroupResponse(
            slug=summary.group.slug,
            name=summary.group.name,
            proxies=summary.enabled,
            gateway=f"http://{host}:{summary.group.port}" if summary.group.port else None,
        )
        for summary in await list_groups(unit_of_work)
    ]
