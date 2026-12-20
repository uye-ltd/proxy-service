from pathlib import Path
from typing import Final

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.web.consumers import router as consumers_router
from app.web.groups import router as groups_router
from app.web.proxies import router as proxies_router
from app.web.security import require_same_origin

STATIC: Final[StaticFiles] = StaticFiles(directory=Path(__file__).parent / "static")

router = APIRouter(include_in_schema=False)


@router.get("/")
@router.get("/admin")
async def home() -> RedirectResponse:
    """Open the proxy list."""
    return RedirectResponse("/admin/proxies")


for section in (proxies_router, groups_router, consumers_router):
    router.include_router(section, prefix="/admin", dependencies=[Depends(require_same_origin)])
