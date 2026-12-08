"""Correlation-ID middleware (NFR-34/38).

Accepts an inbound `X-Correlation-ID` (e.g. from the telephony provider or an upstream
worker) or creates one, exposes it to logging, and echoes it on the response.
"""

import re
import time

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.errors import error_body
from app.core.ids import IdPrefix, new_id
from app.core.logging import get_logger, reset_correlation_id, set_correlation_id

HEADER = "X-Correlation-ID"
# Only accept short, safe inbound IDs so headers can't inject junk into logs.
_SAFE_ID = re.compile(r"^[A-Za-z0-9_\-.:]{1,128}$")

logger = get_logger("app.request")


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        inbound = request.headers.get(HEADER)
        correlation_id = (
            inbound if inbound and _SAFE_ID.match(inbound) else new_id(IdPrefix.CORRELATION)
        )
        token = set_correlation_id(correlation_id)
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception as exc:
                # Unhandled errors would otherwise reach Starlette's outermost handler after
                # the correlation ID is reset; answer here so the 500 still carries it.
                logger.exception("unhandled error", extra={"error_type": type(exc).__name__})
                response = JSONResponse(
                    status_code=500,
                    content=error_body(
                        "INTERNAL_ERROR", "An unexpected error occurred.", retryable=True
                    ),
                )
            response.headers[HEADER] = correlation_id
            logger.info(
                "request handled",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            return response
        finally:
            reset_correlation_id(token)
