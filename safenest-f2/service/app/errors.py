"""Shared error body of the platform (component design, Table 14).

Every error is {"error": {"code", "message", "requestId", "details"}}.
F2 adds DEVICE_OFFLINE with HTTP 409 (section 2.4).
"""
from __future__ import annotations

import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    408: "TIMEOUT",
    409: "CONFLICT",
    429: "RATE_LIMITED",
    502: "UPSTREAM",
    503: "SERVICE_UNAVAILABLE",
    504: "UPSTREAM",
}


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code or CODES.get(status, "ERROR")
        self.message = message
        self.details = details or {}


def bad_request(message: str, **details) -> ApiError:
    return ApiError(400, message, details=details)


def forbidden(message: str = "Role or house not allowed") -> ApiError:
    return ApiError(403, message)


def not_found(message: str = "Not found") -> ApiError:
    return ApiError(404, message)


def conflict(message: str, **details) -> ApiError:
    return ApiError(409, message, details=details)


def device_offline(device_id: str) -> ApiError:
    return ApiError(409, f"Device {device_id} is offline", code="DEVICE_OFFLINE", details={"deviceId": device_id})


class UpstreamError(ApiError):
    """A neighbour (F4, broker) is down. Writes are refused (section 2.4)."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(status, message)


def _body(request: Request, status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    rid = request.headers.get("X-Request-Id") or f"req-{uuid.uuid4().hex[:12]}"
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "requestId": rid, "details": details or {}}},
        headers={"X-Request-Id": rid},
    )


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return _body(request, exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        fields = {".".join(str(p) for p in e["loc"] if p != "body"): e["msg"] for e in exc.errors()}
        return _body(request, 400, "BAD_REQUEST", "A field is wrong", {"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        return _body(request, exc.status_code, CODES.get(exc.status_code, "ERROR"), str(exc.detail))
