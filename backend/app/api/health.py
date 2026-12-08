from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.db import database_is_reachable

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz(request: Request) -> JSONResponse:
    """Liveness plus database connectivity. 503 when the database is unreachable."""
    if database_is_reachable(request.app.state.engine):
        return JSONResponse(status_code=200, content={"status": "ok", "database": "ok"})
    return JSONResponse(status_code=503, content={"status": "degraded", "database": "unavailable"})
