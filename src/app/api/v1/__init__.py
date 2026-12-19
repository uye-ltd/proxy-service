from fastapi import APIRouter

from app.api.errors import PROBLEM_RESPONSES
from app.api.v1.groups import router as groups_router

router = APIRouter(prefix="/api/v1", responses=PROBLEM_RESPONSES)
router.include_router(groups_router)
