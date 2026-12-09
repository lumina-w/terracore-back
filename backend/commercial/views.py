"""Internal commercial API for Lúmina OS: `/internal/commercial/v1/` (LW-STD-IPI).

Not part of the public API: no session, no tenant scoping (the caller is a
service, never a user), no public schema (`schema = None`), its own problem
codes, throttle, statement timeout and access log.
"""

import logging
import re
import time
from datetime import date, datetime
from typing import Any

from django.conf import settings
from django.db import connection, transaction
from django.http import Http404
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.permissions import BasePermission
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from commercial.authentication import ServiceAssertionAuthentication, ServicePrincipal
from commercial.models import CommercialEventType, InternalAccessLog
from commercial.problems import (
    REQUEST_ID_HEADER,
    InternalProblem,
    internal_exception_handler,
    problem,
    resolve_request_id,
)
from commercial.selectors import (
    account_detail,
    account_page,
    activity_rows,
    event_page,
    parse_aware_datetime,
    payment_page,
    subscription_page,
)
from commercial.services.activity import EVENT_RETENTION_DAYS
from commercial.services.outbox import committed_watermark
from commercial.snapshots import (
    ACTIVE,
    DELETED,
    PAYMENT_STATUS,
    SUBSCRIPTION_STATUS,
    SUSPENDED,
    plans,
)

CONTRACT_VERSION = "1.1.0"
STANDARD_VERSION = "1.3.0"
CAPABILITIES = ["accounts", "events", "activity", "plans", "subscriptions", "payments"]
STATEMENT_TIMEOUT_MS = 5000
MAX_LIMIT = 500

logger = logging.getLogger(__name__)


class HasScope(BasePermission):
    def has_permission(self, request: Request, view: Any) -> bool:
        principal = request.auth
        if not isinstance(principal, ServicePrincipal):
            raise InternalProblem(401, "unauthenticated")
        scope = view.required_scope
        if scope is not None and scope not in principal.scopes:
            raise InternalProblem(403, "insufficient_scope", f"Requires {scope}.")
        return True


class InternalThrottle(SimpleRateThrottle):
    """Per signing key, separate from every public throttle."""

    scope = "internal"

    def get_cache_key(self, request: Request, view: Any) -> str | None:
        principal = request.auth
        if not isinstance(principal, ServicePrincipal):
            return None
        return f"throttle_internal_{principal.kid}"


def _limit(request: Request) -> int:
    raw = request.query_params.get("limit", "100")
    # fullmatch on [0-9]: str.isdigit() also accepts characters such as "²"
    # that int() refuses.
    if not re.fullmatch(r"[0-9]{1,4}", raw) or not 1 <= int(raw) <= MAX_LIMIT:
        raise InternalProblem(400, "invalid_parameter", f"`limit` is 1 to {MAX_LIMIT}.")
    return int(raw)


def _datetime(request: Request, name: str) -> datetime | None:
    raw = request.query_params.get(name)
    if raw is None:
        return None
    value = parse_aware_datetime(raw)
    if value is None:
        raise InternalProblem(400, "invalid_parameter", f"`{name}` is an RFC 3339 instant.")
    return value


def _date(request: Request, name: str) -> date:
    try:
        value = parse_date(request.query_params.get(name, ""))
    except ValueError:  # well formed but impossible, such as 2026-02-30
        value = None
    if value is None:
        raise InternalProblem(400, "invalid_parameter", f"`{name}` is a required date.")
    return value


def _page(next_cursor: str | None, has_more: bool) -> dict[str, Any]:
    return {"next_cursor": next_cursor, "has_more": has_more}


def product_slug() -> str:
    """Contract `product` identifier, the first part of the `<product>:<env>` audience."""
    return str(settings.INTERNAL_COMMERCIAL_AUDIENCE).split(":", 1)[0]


class InternalView(APIView):
    schema = None
    authentication_classes = [ServiceAssertionAuthentication]
    permission_classes = [HasScope]
    throttle_classes = [InternalThrottle]
    renderer_classes = [JSONRenderer]
    http_method_names = ["get", "head"]
    required_scope: str | None = "commercial.meta:read"
    record_count = 0
    request_id = ""

    def get_exception_handler(self) -> Any:
        return internal_exception_handler

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        if not settings.INTERNAL_COMMERCIAL_API_ENABLED:
            raise Http404
        super().initial(request, *args, **kwargs)

    def dispatch(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        self.request_id = resolve_request_id(request.META.get("HTTP_X_REQUEST_ID"))
        try:
            with transaction.atomic():
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
                response = super().dispatch(request, *args, **kwargs)
        except Exception:
            # Outside the rolled-back transaction, so the access log row is still written.
            logger.exception("internal api error", extra={"request_id": self.request_id})
            response = self.finalize_response(
                self.request, problem(500, "internal_error", request_id=self.request_id)
            )
        response["Cache-Control"] = "no-store"
        response[REQUEST_ID_HEADER] = self.request_id
        if settings.INTERNAL_COMMERCIAL_API_ENABLED:
            self._log(response, started)
        return response

    def _log(self, response: Any, started: float) -> None:
        principal = getattr(self.request, "auth", None)
        if not isinstance(principal, ServicePrincipal):
            principal = None
        InternalAccessLog.objects.create(
            kid=principal.kid if principal else "",
            jti_hash=principal.jti_hash if principal else "",
            scope=self.required_scope or "",
            path=self.request.path[:200],
            status=response.status_code,
            record_count=self.record_count,
            latency_ms=int((time.monotonic() - started) * 1000),
            request_id=self.request_id,
        )


class MetaView(InternalView):
    def get(self, request: Request) -> Response:
        return Response(
            {
                "product": product_slug(),
                "environment": settings.INTERNAL_COMMERCIAL_AUDIENCE.rsplit(":", 1)[-1],
                "contract_version": CONTRACT_VERSION,
                "standard_version": STANDARD_VERSION,
                "capabilities": CAPABILITIES,
                "reporting_timezone": settings.COMMERCIAL_REPORTING_TIMEZONE,
                "event_retention_days": EVENT_RETENTION_DAYS,
                "server_time": timezone.now().isoformat().replace("+00:00", "Z"),
            }
        )


class HealthView(InternalView):
    def get(self, request: Request) -> Response:
        return Response(
            {
                "status": "ok",
                "latest_event_sequence": str(committed_watermark()),
                "checked_at": timezone.now().isoformat().replace("+00:00", "Z"),
            }
        )


class AccountListView(InternalView):
    required_scope = "commercial.accounts:read"

    def get(self, request: Request) -> Response:
        status = request.query_params.get("status")
        if status not in (None, ACTIVE, SUSPENDED, DELETED):
            raise InternalProblem(400, "invalid_parameter", "Unknown `status`.")
        include = request.query_params.get("include_deleted", "false")
        if include not in ("true", "false"):
            raise InternalProblem(400, "invalid_parameter", "`include_deleted` is true or false.")
        rows, next_cursor, has_more = account_page(
            limit=_limit(request),
            cursor=request.query_params.get("cursor"),
            updated_since=_datetime(request, "updated_since"),
            status=status,
            include_deleted=include == "true",
        )
        self.record_count = len(rows)
        return Response({"data": rows, "page": _page(next_cursor, has_more)})


class AccountDetailView(InternalView):
    required_scope = "commercial.accounts:read"

    def get(self, request: Request, account_id: str) -> Response:
        account = account_detail(account_id)
        if account is None:
            raise InternalProblem(404, "not_found")
        self.record_count = 1
        return Response(account)


class EventListView(InternalView):
    required_scope = "commercial.events:read"

    def get(self, request: Request) -> Response:
        raw_types = request.query_params.get("types")
        types = [t for t in raw_types.split(",") if t] if raw_types else None
        if types and not set(types) <= set(CommercialEventType.values):
            raise InternalProblem(400, "invalid_parameter", "Unknown event type.")
        rows, next_cursor, has_more = event_page(
            limit=_limit(request), after=request.query_params.get("after"), types=types
        )
        self.record_count = len(rows)
        return Response({"data": rows, "page": _page(next_cursor, has_more)})


class ActivityDailyView(InternalView):
    required_scope = "commercial.activity:read"

    def get(self, request: Request) -> Response:
        rows = activity_rows(_date(request, "from"), _date(request, "to"))
        self.record_count = len(rows)
        return Response({"data": rows})


class UnknownPathView(InternalView):
    """Any other path of the namespace: authenticated, then `not_found` as a problem."""

    required_scope = None

    def get(self, request: Request, path: str) -> Response:
        raise InternalProblem(404, "not_found")


class NotSupportedView(InternalView):
    """The commercial profile: TerraCore has no catalog records yet."""

    required_scope = None

    def get(self, request: Request) -> Response:
        raise InternalProblem(404, "capability_not_supported")


def _filter(request: Request, name: str, allowed: set[str]) -> str | None:
    value = request.query_params.get(name)
    if value is not None and value not in allowed:
        raise InternalProblem(400, "invalid_parameter", f"Unknown `{name}`.")
    return value


class PlanListView(InternalView):
    required_scope = "commercial.subscriptions:read"

    def get(self, request: Request) -> Response:
        rows = plans()
        self.record_count = len(rows)
        return Response({"data": rows})


class SubscriptionListView(InternalView):
    required_scope = "commercial.subscriptions:read"

    def get(self, request: Request) -> Response:
        rows, next_cursor, has_more = subscription_page(
            limit=_limit(request),
            cursor=request.query_params.get("cursor"),
            updated_since=_datetime(request, "updated_since"),
            status=_filter(request, "status", {*SUBSCRIPTION_STATUS.values(), "expired", "free"}),
            account_id=request.query_params.get("account_id"),
        )
        self.record_count = len(rows)
        return Response({"data": rows, "page": _page(next_cursor, has_more)})


class PaymentListView(InternalView):
    required_scope = "commercial.payments:read"

    def get(self, request: Request) -> Response:
        statuses = {*PAYMENT_STATUS.values(), "refunded", "partially_refunded", "canceled"}
        rows, next_cursor, has_more = payment_page(
            limit=_limit(request),
            cursor=request.query_params.get("cursor"),
            updated_since=_datetime(request, "updated_since"),
            status=_filter(request, "status", statuses),
            account_id=request.query_params.get("account_id"),
        )
        self.record_count = len(rows)
        return Response({"data": rows, "page": _page(next_cursor, has_more)})
