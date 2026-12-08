"""Standard error model (api_design §12).

Every error leaves the API as:
    {"error": {"code", "message", "retryable", "details", "correlation_id"}}

`code` is a stable machine-readable value; `message` is safe to show to the agent.
`retryable` separates transient failures from business-rule failures (NFR-15).
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_correlation_id, get_logger

logger = get_logger(__name__)


class AppError(Exception):
    """A business or infrastructure error with a stable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 400,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retryable = retryable
        self.details = details or {}


def error_body(
    code: str, message: str, *, retryable: bool = False, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "retryable": retryable,
            "details": details or {},
            "correlation_id": get_correlation_id(),
        }
    }


async def _app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    logger.info(
        "request failed with business error",
        extra={"error_code": exc.code, "retryable": exc.retryable},
    )
    return JSONResponse(
        status_code=exc.http_status,
        content=error_body(exc.code, exc.message, retryable=exc.retryable, details=exc.details),
    )


async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Only field locations and messages; never echo submitted values back.
    problems = [{"loc": list(e.get("loc", ())), "msg": e.get("msg", "")} for e in exc.errors()]
    return JSONResponse(
        status_code=422,
        content=error_body(
            "INVALID_REQUEST", "The request is invalid.", details={"problems": problems}
        ),
    )


async def _http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = "NOT_FOUND" if exc.status_code == 404 else f"HTTP_{exc.status_code}"
    return JSONResponse(status_code=exc.status_code, content=error_body(code, str(exc.detail)))


def register_error_handlers(app: FastAPI) -> None:
    """Unhandled exceptions are answered by CorrelationIdMiddleware (see middleware.py)."""
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
