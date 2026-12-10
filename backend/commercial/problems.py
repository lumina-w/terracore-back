"""RFC 9457 problems of the internal commercial API.

Codes are the closed catalogue of the internal contract (`Problem.code` in
`contract/internal-commercial/v1/openapi.yaml`), not the public `ErrorCode`.
Every problem carries the `request_id` of the request (IPI-OBS-05); a `5xx`
carries nothing else beyond its code (IPI-ERR-02).
"""

import uuid
from typing import Any

from django.http import Http404
from rest_framework import exceptions as drf
from rest_framework.response import Response

PROBLEM_CONTENT_TYPE = "application/problem+json"
PROBLEM_BASE_URI = "urn:lumina-w:internal-commercial:problem:"
REQUEST_ID_HEADER = "X-Request-ID"

TITLES = {
    "unauthenticated": "Unauthenticated",
    "token_expired": "Token expired",  # nosec B105 - problem title
    "invalid_audience": "Invalid audience",
    "unknown_key": "Unknown key",
    "replayed_token": "Replayed token",  # nosec B105 - problem title
    "insufficient_scope": "Insufficient scope",
    "invalid_parameter": "Invalid parameter",
    "invalid_cursor": "Invalid cursor",
    "range_too_large": "Range too large",
    "not_found": "Not found",
    "method_not_allowed": "Method not allowed",
    "capability_not_supported": "Capability not supported",
    "cursor_expired": "Cursor expired",
    "rate_limited": "Rate limited",
    "unavailable": "Unavailable",
    "internal_error": "Internal error",
}


class InternalProblem(drf.APIException):
    def __init__(
        self, status: int, code: str, detail: str = "", headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(detail or TITLES[code])
        self.status_code = status
        self.problem_code = code
        self.headers = headers or {}


def resolve_request_id(raw: str | None) -> str:
    """The caller's `X-Request-ID` when it is a canonical UUID, else a new UUID4.

    Only the parsed value is ever echoed, never the raw header.
    """
    if raw and len(raw) == 36:
        try:
            parsed = uuid.UUID(raw)
        except ValueError:
            parsed = None
        if parsed is not None and str(parsed) == raw.lower():
            return str(parsed)
    return str(uuid.uuid4())


def problem(
    status: int, code: str, detail: str = "", headers: Any = None, request_id: str = ""
) -> Response:
    body = {
        "type": PROBLEM_BASE_URI + code,
        "title": TITLES[code],
        "status": status,
        "code": code,
    }
    if detail and status < 500:
        body["detail"] = detail
    if request_id:
        body["request_id"] = request_id
    response = Response(body, status=status, headers=headers)
    response.content_type = PROBLEM_CONTENT_TYPE
    return response


def internal_exception_handler(exc: Exception, context: dict[str, Any]) -> Response:
    """Every expected error of the namespace as a problem.

    Anything else is re-raised; `InternalView.dispatch` answers it as
    `internal_error`.
    """
    rid = getattr(context.get("view"), "request_id", "")
    if isinstance(exc, InternalProblem):
        return problem(
            exc.status_code, exc.problem_code, str(exc.detail), exc.headers, request_id=rid
        )
    if isinstance(exc, Http404 | drf.NotFound):
        return problem(404, "not_found", request_id=rid)
    if isinstance(exc, drf.Throttled):
        wait = int(getattr(exc, "wait", None) or 1)
        return problem(429, "rate_limited", headers={"Retry-After": str(wait)}, request_id=rid)
    if isinstance(exc, drf.MethodNotAllowed):
        return problem(405, "method_not_allowed", "Only GET and HEAD are allowed.", request_id=rid)
    if isinstance(exc, drf.NotAuthenticated | drf.AuthenticationFailed):
        return problem(401, "unauthenticated", request_id=rid)
    if isinstance(exc, drf.PermissionDenied):
        return problem(403, "insufficient_scope", request_id=rid)
    if isinstance(exc, drf.APIException):
        return problem(exc.status_code, "invalid_parameter", str(exc.detail), request_id=rid)
    raise exc
