"""Application error taxonomy and the JSON error envelope.

Every error response has the shape
    {"error": {"code": "<machine_readable>", "message": "...", "details": ...}}
so the dashboard and the agent can branch on `code` rather than on prose.
"""

from collections.abc import Mapping
from typing import Any, ClassVar

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class AppError(Exception):
    """Base class for errors that are safe to show to API clients."""

    code: ClassVar[str] = "app_error"
    status_code: ClassVar[int] = 400
    default_message: ClassVar[str] = "The request could not be completed."
    headers: ClassVar[Mapping[str, str] | None] = None

    def __init__(self, message: str | None = None, *, details: Mapping[str, Any] | None = None):
        self.message = message or self.default_message
        self.details = dict(details) if details else None
        super().__init__(self.message)


class UnauthenticatedError(AppError):
    code = "unauthenticated"
    status_code = 401
    default_message = "Authentication is required."
    headers = {"WWW-Authenticate": "Bearer"}  # noqa: RUF012  # read-only by convention


class ForbiddenError(AppError):
    code = "forbidden"
    status_code = 403
    default_message = "You do not have permission to do this."


class NotFoundError(AppError):
    code = "not_found"
    status_code = 404
    default_message = "The requested resource was not found."


class ConflictError(AppError):
    code = "conflict"
    status_code = 409
    default_message = "The request conflicts with the current state."


class TooManyRequestsError(AppError):
    code = "too_many_requests"
    status_code = 429
    default_message = "Too many requests. Try again later."


class InvalidCredentialsError(UnauthenticatedError):
    code = "invalid_credentials"
    default_message = "The email or password is incorrect."


class InvalidRequestError(AppError):
    code = "invalid_request"
    status_code = 422
    default_message = "The request is invalid."


class SlotTakenError(ConflictError):
    code = "slot_taken"
    default_message = "That time is no longer available."


class SlotBusyError(AppError):
    """Too much contention to decide right now. Nothing was saved; retrying is safe."""

    code = "slot_busy"
    status_code = 503
    default_message = "That time is being booked by someone else. Please try again."


class OutsideHoursError(AppError):
    code = "outside_hours"
    status_code = 422
    default_message = "The staff member is not working at that time."


class SlotInPastError(AppError):
    code = "in_the_past"
    status_code = 422
    default_message = "That time has already passed."


class ServiceNotOfferedError(AppError):
    code = "service_not_offered"
    status_code = 422
    default_message = "That staff member does not offer this service."


class BookingNotActiveError(ConflictError):
    code = "booking_not_active"
    default_message = "This booking has been cancelled."


class ChangeRequestPendingError(ConflictError):
    code = "change_request_pending"
    default_message = "This booking already has a request waiting for a decision."


class ChangeRequestClosedError(ConflictError):
    code = "change_request_closed"
    default_message = "This request has already been decided."


class HoldExpiredError(ConflictError):
    code = "hold_expired"
    default_message = "That time is no longer being held. Please check availability again."


class HandoffAlreadyClaimedError(ConflictError):
    code = "handoff_already_claimed"
    default_message = "Someone else is already handling this handoff."


class HandoffClosedError(ConflictError):
    code = "handoff_closed"
    default_message = "This handoff has already been resolved."


class IdempotencyKeyReusedError(ConflictError):
    code = "idempotency_key_reused"
    default_message = "This idempotency key was already used with a different request."


_HTTP_STATUS_CODES = {
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
}


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = jsonable_encoder(details)
    return JSONResponse({"error": body}, status_code=status_code, headers=headers)


def internal_error_response(request_id: str) -> JSONResponse:
    """Generic 500: never leaks exception text; the request id links to the logs."""
    return error_response(
        500,
        "internal_error",
        "An unexpected error occurred.",
        details={"request_id": request_id},
    )


async def _app_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)  # noqa: S101  # registered for AppError only
    return error_response(exc.status_code, exc.code, exc.message, exc.details, exc.headers)


async def _validation_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    return error_response(422, "validation_error", "The request is invalid.", exc.errors())


async def _http_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101
    return error_response(
        exc.status_code,
        _HTTP_STATUS_CODES.get(exc.status_code, "http_error"),
        str(exc.detail),
        headers=exc.headers,
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
