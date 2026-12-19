from typing import Final
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

SAFE_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD"})


async def require_same_origin(request: Request) -> None:
    """Reject changes requested by other sites; the admin interface has no login to stop them."""
    if request.method in SAFE_METHODS:
        return

    site = request.headers.get("Sec-Fetch-Site")
    if site is None:
        # Browsers omit Sec-Fetch-Site on plain HTTP but always send Origin with a change.
        origin = urlsplit(request.headers.get("Origin", ""))
        same = bool(origin.netloc) and origin.netloc == request.headers.get("Host")
    else:
        same = site == "same-origin"
    if not same:
        raise HTTPException(status_code=403, detail="Changes are accepted only from this site")
