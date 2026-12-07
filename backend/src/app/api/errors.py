"""Map domain errors (``app.services.errors``) to HTTP responses, once for the whole API."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.services.errors import (
    AmbiguousError,
    AuthenticationError,
    ConflictError,
    DomainError,
    InvalidInputError,
    NotFoundError,
    RateLimitedError,
)

STATUS_CODES: dict[type[DomainError], int] = {
    InvalidInputError: 422,
    NotFoundError: 404,
    AmbiguousError: 409,
    ConflictError: 409,
    AuthenticationError: 401,
    RateLimitedError: 429,
}


async def _handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
    status_code = next((code for cls, code in STATUS_CODES.items() if isinstance(exc, cls)), 400)
    headers = {"WWW-Authenticate": "Bearer"} if isinstance(exc, AuthenticationError) else None
    return JSONResponse(status_code=status_code, content={"detail": str(exc)}, headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _handle_domain_error)
