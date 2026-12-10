"""RFC 9457 problems of the catalog surfaces (`/api/v1/public/*`, `/internal/catalog/v1/*`).

The rest of the TerraCore API keeps its own `{"detail", "code"}` error contract
(`core/exception_handler.py`); only the catalog views use this handler, because
the catalog contract (`contract/catalog/v1/openapi.yaml`) is shared by every
Lúmina W product.
"""

import logging
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import exceptions as drf
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)

PROBLEM_CONTENT_TYPE = "application/problem+json"
PROBLEM_BASE_URI = "urn:lumina-w:catalog:problem:"


class ErrorCode:
    VALIDATION_ERROR = "validation_error"
    AUTHENTICATION_REQUIRED = "authentication_required"
    PERMISSION_DENIED = "permission_denied"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    NOT_ACCEPTABLE = "not_acceptable"
    STALE_UPDATE = "stale_update"
    DUPLICATE_CODE = "duplicate_code"
    FEATURE_IN_USE = "feature_in_use"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    IDEMPOTENCY_KEY_REUSED = "idempotency_key_reused"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"


TITLES: dict[str, str] = {
    ErrorCode.VALIDATION_ERROR: "Validation error",
    ErrorCode.AUTHENTICATION_REQUIRED: "Authentication required",
    ErrorCode.PERMISSION_DENIED: "Permission denied",
    ErrorCode.NOT_FOUND: "Not found",
    ErrorCode.METHOD_NOT_ALLOWED: "Method not allowed",
    ErrorCode.NOT_ACCEPTABLE: "Not acceptable",
    ErrorCode.STALE_UPDATE: "The resource changed since you read it",
    ErrorCode.DUPLICATE_CODE: "That code is already in use",
    ErrorCode.FEATURE_IN_USE: "The feature is still linked to a plan",
    ErrorCode.PAYLOAD_TOO_LARGE: "Payload too large",
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: "Unsupported media type",
    ErrorCode.IDEMPOTENCY_KEY_REUSED: "Idempotency-Key reused with another request",
    ErrorCode.RATE_LIMITED: "Too many requests",
    ErrorCode.SERVER_ERROR: "Server error",
}

_STATUS_CODES = {
    400: ErrorCode.VALIDATION_ERROR,
    401: ErrorCode.AUTHENTICATION_REQUIRED,
    403: ErrorCode.PERMISSION_DENIED,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    406: ErrorCode.NOT_ACCEPTABLE,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    415: ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    429: ErrorCode.RATE_LIMITED,
}


class ApiError(Exception):
    """Business or protocol error rendered as an RFC 9457 problem."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: Any = None,
        *,
        errors: dict[str, list[dict[str, str]]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.errors = errors
        self.headers = headers or {}


def problem_response(
    status: int,
    code: str,
    detail: Any = None,
    *,
    instance: str | None = None,
    errors: dict[str, list[dict[str, str]]] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    body: dict[str, Any] = {
        "type": PROBLEM_BASE_URI + code,
        "title": TITLES.get(code, code),
        "status": status,
        "code": code,
    }
    if detail:
        body["detail"] = str(detail)
    if instance:
        body["instance"] = instance
    if errors:
        body["errors"] = errors
    response = Response(body, status=status, headers=headers)
    response.content_type = PROBLEM_CONTENT_TYPE
    return response


def _flatten(detail: Any, prefix: str = "") -> dict[str, list[dict[str, str]]]:
    """DRF ValidationError detail as {"field.path": [{code, message}]}."""
    out: dict[str, list[dict[str, str]]] = {}
    if isinstance(detail, dict):
        for key, value in detail.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            out.update(_flatten(value, path))
    elif isinstance(detail, list):
        if all(isinstance(item, (drf.ErrorDetail, str)) for item in detail):
            out[prefix or "non_field_errors"] = [
                {"code": getattr(item, "code", "invalid"), "message": str(item)} for item in detail
            ]
        else:
            for index, item in enumerate(detail):
                if item:
                    out.update(_flatten(item, f"{prefix}.{index}" if prefix else str(index)))
    else:
        out[prefix or "non_field_errors"] = [
            {"code": getattr(detail, "code", "invalid"), "message": str(detail)}
        ]
    return out


def problem_exception_handler(exc: Exception, context: dict[str, Any]) -> Response:
    request = context.get("request")
    instance = request.path if request is not None else None

    if isinstance(exc, ApiError):
        return problem_response(
            exc.status,
            exc.code,
            exc.detail,
            instance=instance,
            errors=exc.errors,
            headers=exc.headers,
        )
    if isinstance(exc, Http404):
        exc = drf.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = drf.PermissionDenied()
    if isinstance(exc, drf.ParseError):
        return problem_response(
            400,
            ErrorCode.VALIDATION_ERROR,
            "Malformed request body.",
            instance=instance,
            errors={"non_field_errors": [{"code": "parse_error", "message": str(exc.detail)}]},
        )
    if isinstance(exc, drf.ValidationError):
        return problem_response(
            400,
            ErrorCode.VALIDATION_ERROR,
            "One or more fields are invalid.",
            instance=instance,
            errors=_flatten(exc.detail),
        )
    if isinstance(exc, drf.APIException):
        response = drf_exception_handler(exc, context)
        headers = {}
        if response is not None:
            for header in ("Retry-After", "WWW-Authenticate", "Allow"):
                if header in response:
                    headers[header] = response[header]
        detail = None if isinstance(exc, (drf.NotFound, drf.NotAuthenticated)) else exc.detail
        code = _STATUS_CODES.get(exc.status_code, ErrorCode.SERVER_ERROR)
        return problem_response(exc.status_code, code, detail, instance=instance, headers=headers)

    logger.exception("unhandled catalog error", extra={"path": instance})
    return problem_response(500, ErrorCode.SERVER_ERROR, instance=instance)
