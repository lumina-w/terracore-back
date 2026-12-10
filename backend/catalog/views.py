"""Public read (`/api/v1/public/*`) and internal management (`/internal/catalog/v1/*`) views."""

import hashlib
import json
import logging
import re
import time
import uuid
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404
from rest_framework import exceptions as drf
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.utils.encoders import JSONEncoder
from rest_framework.views import APIView

from catalog.errors import (
    PROBLEM_CONTENT_TYPE,
    ApiError,
    ErrorCode,
    problem_exception_handler,
    problem_response,
)
from catalog.models import (
    CODE_REGEX,
    CatalogChangeLog,
    CatalogIdempotencyRecord,
    CurrencyCode,
    FaqCategory,
    FaqSurface,
    FeatureStatus,
)
from catalog.selectors.catalog import (
    VALID_LANGS,
    compute_etag,
    get_or_create_product_profile,
    get_or_create_technical_profile,
    get_public_faq,
    get_public_feature,
    get_public_parameters,
    get_public_plan,
    get_public_product,
    list_internal_faqs,
    list_internal_features,
    list_internal_plans,
    list_public_faqs,
    list_public_features,
    list_public_plans,
    serialize_faq,
    serialize_feature,
    serialize_plan,
    serialize_product,
    serialize_technical,
)
from catalog.serializers import (
    InternalFaqPatchSerializer,
    InternalFaqWriteSerializer,
    InternalFeaturePatchSerializer,
    InternalFeatureWriteSerializer,
    InternalPlanPatchSerializer,
    InternalPlanWriteSerializer,
    InternalProductPatchSerializer,
    InternalTechnicalPatchSerializer,
)
from catalog.services.catalog import (
    create_faq,
    create_feature,
    create_plan,
    delete_faq,
    delete_feature,
    delete_plan,
    update_faq,
    update_feature,
    update_plan,
    update_product_profile,
    update_technical_profile,
)
from commercial.authentication import ServiceAssertionAuthentication, ServicePrincipal
from commercial.models import InternalAccessLog
from commercial.problems import (
    REQUEST_ID_HEADER,
    InternalProblem,
    internal_exception_handler,
    resolve_request_id,
)
from commercial.problems import (
    problem as internal_problem,
)
from commercial.views import InternalThrottle

logger = logging.getLogger(__name__)

CODE_RE = re.compile(CODE_REGEX)
DEFAULT_PUBLIC_CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=600"
SCOPE_READ = "catalog:read"
SCOPE_WRITE = "catalog:write"


# ------------------------------------------------------------------ helpers


def _parse_lang(request: Request) -> str | None:
    raw = request.query_params.get("lang")
    if raw is None or raw == "":
        return None
    if raw not in VALID_LANGS:
        raise ApiError(
            400,
            ErrorCode.VALIDATION_ERROR,
            "Invalid `lang` parameter.",
            errors={"lang": [{"code": "invalid_choice", "message": "Must be 'es' or 'en'."}]},
        )
    return raw


def _parse_bool_query(request: Request, name: str) -> bool | None:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return None
    if raw.lower() == "true":
        return True
    if raw.lower() == "false":
        return False
    raise ApiError(
        400,
        ErrorCode.VALIDATION_ERROR,
        f"Invalid `{name}` parameter.",
        errors={name: [{"code": "invalid", "message": "Must be 'true' or 'false'."}]},
    )


def _validate_code_param(code: str) -> str:
    if not (2 <= len(code) <= 64 and CODE_RE.match(code)):
        raise ApiError(
            400,
            ErrorCode.VALIDATION_ERROR,
            "Invalid `code` path parameter.",
            errors={"code": [{"code": "invalid", "message": "Must be snake_case."}]},
        )
    return code


def _etag_matches(header: str, etag: str) -> bool:
    if not header:
        return False
    target = etag.removeprefix("W/").strip()
    for part in header.split(","):
        candidate = part.strip()
        if candidate == "*" or candidate.removeprefix("W/").strip() == target:
            return True
    return False


def _public_cached_response(request: Request, payload: Any) -> Response:
    etag = compute_etag(payload)
    cache_control = getattr(settings, "CATALOG_PUBLIC_CACHE_CONTROL", DEFAULT_PUBLIC_CACHE_CONTROL)
    headers = {"ETag": etag, "Cache-Control": cache_control}
    if _etag_matches(request.META.get("HTTP_IF_NONE_MATCH", ""), etag):
        return Response(status=304, headers=headers)
    return Response(payload, status=200, headers=headers)


# ------------------------------------------------------------------ public views


class PublicCatalogThrottle(AnonRateThrottle):
    scope = "public_catalog"


class PublicCatalogView(APIView):
    """Unauthenticated, cacheable read-only surface (`/api/v1/public/*`)."""

    schema = None
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]
    throttle_classes = [PublicCatalogThrottle]
    renderer_classes = [JSONRenderer]
    http_method_names = ["get", "head"]

    def get_exception_handler(self) -> Any:
        return problem_exception_handler


class PublicProductView(PublicCatalogView):
    def get(self, request: Request) -> Response:
        lang = _parse_lang(request)
        return _public_cached_response(request, get_public_product(lang=lang))


class PublicFeatureListView(PublicCatalogView):
    def get(self, request: Request) -> Response:
        lang = _parse_lang(request)
        status_param = request.query_params.get("status") or None
        if status_param is not None and status_param not in FeatureStatus.values:
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                "Invalid `status` parameter.",
                errors={
                    "status": [{"code": "invalid_choice", "message": "Unknown feature status."}]
                },
            )
        category_param = request.query_params.get("category") or None
        if category_param is not None and not CODE_RE.match(category_param):
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                "Invalid `category` parameter.",
                errors={"category": [{"code": "invalid", "message": "Must be snake_case."}]},
            )
        highlighted = _parse_bool_query(request, "highlighted")
        items = list_public_features(
            lang=lang, status=status_param, category=category_param, highlighted=highlighted
        )
        return _public_cached_response(request, {"items": items})


class PublicFeatureDetailView(PublicCatalogView):
    def get(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        lang = _parse_lang(request)
        data = get_public_feature(code, lang=lang)
        if data is None:
            raise ApiError(404, ErrorCode.NOT_FOUND, f"Feature '{code}' not found.")
        return _public_cached_response(request, data)


class PublicPlanListView(PublicCatalogView):
    def get(self, request: Request) -> Response:
        lang = _parse_lang(request)
        currency = request.query_params.get("currency") or None
        if currency is not None and currency not in CurrencyCode.values:
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                "Invalid `currency` parameter.",
                errors={"currency": [{"code": "invalid_choice", "message": "Must be COP or USD."}]},
            )
        items = list_public_plans(lang=lang, currency=currency)
        return _public_cached_response(request, {"items": items})


class PublicPlanDetailView(PublicCatalogView):
    def get(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        lang = _parse_lang(request)
        currency = request.query_params.get("currency") or None
        if currency is not None and currency not in CurrencyCode.values:
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                "Invalid `currency` parameter.",
                errors={"currency": [{"code": "invalid_choice", "message": "Must be COP or USD."}]},
            )
        data = get_public_plan(code, lang=lang, currency=currency)
        if data is None:
            raise ApiError(404, ErrorCode.NOT_FOUND, f"Plan '{code}' not found.")
        return _public_cached_response(request, data)


class PublicFaqListView(PublicCatalogView):
    def get(self, request: Request) -> Response:
        lang = _parse_lang(request)
        surface = request.query_params.get("surface") or None
        if surface is not None and surface not in FaqSurface.values:
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                "Invalid `surface` parameter.",
                errors={
                    "surface": [{"code": "invalid_choice", "message": "Must be landing or docs."}]
                },
            )
        category = request.query_params.get("category") or None
        if category is not None and category not in FaqCategory.values:
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                "Invalid `category` parameter.",
                errors={
                    "category": [{"code": "invalid_choice", "message": "Unknown FAQ category."}]
                },
            )
        items = list_public_faqs(lang=lang, surface=surface, category=category)
        return _public_cached_response(request, {"items": items})


class PublicFaqDetailView(PublicCatalogView):
    def get(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        lang = _parse_lang(request)
        data = get_public_faq(code, lang=lang)
        if data is None:
            raise ApiError(404, ErrorCode.NOT_FOUND, f"FAQ '{code}' not found.")
        return _public_cached_response(request, data)


class PublicParametersView(PublicCatalogView):
    def get(self, request: Request) -> Response:
        return _public_cached_response(request, get_public_parameters())


# ------------------------------------------------------------------ internal views


class HasCatalogScope(BasePermission):
    def has_permission(self, request: Request, view: Any) -> bool:
        principal = request.auth
        if not isinstance(principal, ServicePrincipal):
            raise InternalProblem(401, "unauthenticated")
        required = SCOPE_READ if request.method in ("GET", "HEAD") else SCOPE_WRITE
        if required not in principal.scopes:
            raise InternalProblem(403, "insufficient_scope", f"Requires {required}.")
        return True


def _catalog_internal_exception_handler(exc: Exception, context: dict[str, Any]) -> Response:
    if isinstance(exc, InternalProblem):
        return internal_exception_handler(exc, context)
    if isinstance(exc, (ApiError, drf.ValidationError, drf.ParseError)):
        response = problem_exception_handler(exc, context)
        if response is not None:
            return response
    if isinstance(exc, Http404 | drf.NotFound):
        return problem_response(404, ErrorCode.NOT_FOUND)
    if isinstance(exc, drf.MethodNotAllowed):
        return problem_response(405, ErrorCode.METHOD_NOT_ALLOWED)
    if isinstance(exc, drf.Throttled):
        wait = int(getattr(exc, "wait", None) or 1)
        return problem_response(429, ErrorCode.RATE_LIMITED, headers={"Retry-After": str(wait)})
    if isinstance(exc, drf.NotAuthenticated | drf.AuthenticationFailed):
        return internal_exception_handler(exc, context)
    if isinstance(exc, drf.PermissionDenied):
        return internal_exception_handler(exc, context)
    raise exc


def _request_body_hash(data: Any) -> str:
    canonical = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parse_optional_idempotency_key(request: Request) -> str | None:
    raw = request.META.get("HTTP_IDEMPOTENCY_KEY", "").strip()
    if not raw:
        return None
    try:
        parsed = uuid.UUID(raw)
    except ValueError as exc:
        raise ApiError(
            400,
            ErrorCode.VALIDATION_ERROR,
            "Invalid Idempotency-Key header.",
            errors={"Idempotency-Key": [{"code": "invalid", "message": "Must be a valid UUID."}]},
        ) from exc
    return str(parsed)


class InternalCatalogView(APIView):
    """Authenticated management surface for Lúmina OS (`/internal/catalog/v1/*`)."""

    schema = None
    authentication_classes = [ServiceAssertionAuthentication]
    permission_classes = [HasCatalogScope]
    throttle_classes = [InternalThrottle]
    renderer_classes = [JSONRenderer]
    request_id = ""
    record_count = 0

    def get_exception_handler(self) -> Any:
        return _catalog_internal_exception_handler

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        if not settings.INTERNAL_CATALOG_API_ENABLED:
            raise Http404
        super().initial(request, *args, **kwargs)

    def _actor_ref(self, request: Request) -> str:
        principal = request.auth
        if isinstance(principal, ServicePrincipal):
            return principal.kid
        return ""

    def dispatch(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        self.request_id = resolve_request_id(request.META.get("HTTP_X_REQUEST_ID"))
        try:
            response = super().dispatch(request, *args, **kwargs)
        except Exception:
            logger.exception("internal catalog api error", extra={"request_id": self.request_id})
            response = self.finalize_response(
                self.request, internal_problem(500, "internal_error", request_id=self.request_id)
            )
        response["Cache-Control"] = "no-store"
        response[REQUEST_ID_HEADER] = self.request_id
        if settings.INTERNAL_CATALOG_API_ENABLED:
            self._log_access(response, started)
        return response

    def _log_access(self, response: Any, started: float) -> None:
        principal = getattr(self.request, "auth", None)
        if not isinstance(principal, ServicePrincipal):
            principal = None
        scope = SCOPE_READ if self.request.method in ("GET", "HEAD") else SCOPE_WRITE
        InternalAccessLog.objects.create(
            kid=principal.kid if principal else "",
            jti_hash=principal.jti_hash if principal else "",
            scope=scope,
            path=self.request.path[:200],
            status=response.status_code,
            record_count=self.record_count,
            latency_ms=int((time.monotonic() - started) * 1000),
            request_id=self.request_id,
        )

    def _run_idempotent_post(self, request: Request, scope: str, handler: Any) -> Response:
        key = _parse_optional_idempotency_key(request)
        if key is None:
            return handler()
        kid = self._actor_ref(request)
        body_hash = _request_body_hash(request.data)
        existing = CatalogIdempotencyRecord.objects.filter(kid=kid, scope=scope, key=key).first()
        if existing is not None:
            if existing.request_hash != body_hash:
                raise ApiError(
                    409,
                    ErrorCode.IDEMPOTENCY_KEY_REUSED,
                    "Idempotency-Key reused with a different request payload.",
                )
            return Response(existing.response_body, status=existing.response_status)

        response = handler()
        if response.status_code < 500:
            try:
                with transaction.atomic():
                    CatalogIdempotencyRecord.objects.create(
                        kid=kid,
                        scope=scope,
                        key=key,
                        request_hash=body_hash,
                        response_status=response.status_code,
                        response_body=json.loads(json.dumps(response.data, cls=JSONEncoder)),
                    )
            except IntegrityError:
                pass
        return response


class InternalProductView(InternalCatalogView):
    http_method_names = ["get", "head", "patch"]

    def get(self, request: Request) -> Response:
        profile = get_or_create_product_profile()
        self.record_count = 1
        return Response(serialize_product(profile))

    def patch(self, request: Request) -> Response:
        serializer = InternalProductPatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        profile = update_product_profile(
            serializer.validated_data,
            if_unmodified_since=request.META.get("HTTP_IF_UNMODIFIED_SINCE"),
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        self.record_count = 1
        return Response(serialize_product(profile))


class InternalTechnicalView(InternalCatalogView):
    """Commercial status and technical map of the product (mikairo-back ADR 0017)."""

    http_method_names = ["get", "head", "patch"]

    def get(self, request: Request) -> Response:
        self.record_count = 1
        return Response(serialize_technical(get_or_create_technical_profile()))

    def patch(self, request: Request) -> Response:
        serializer = InternalTechnicalPatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        profile = update_technical_profile(
            serializer.validated_data,
            if_unmodified_since=request.META.get("HTTP_IF_UNMODIFIED_SINCE"),
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        self.record_count = 1
        return Response(serialize_technical(profile))


class InternalFeatureListView(InternalCatalogView):
    http_method_names = ["get", "head", "post"]

    def get(self, request: Request) -> Response:
        items = list_internal_features()
        self.record_count = len(items)
        return Response({"items": items})

    def post(self, request: Request) -> Response:
        def _create() -> Response:
            serializer = InternalFeatureWriteSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            feature = create_feature(
                serializer.validated_data,
                actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
                actor_ref=self._actor_ref(request),
                request_id=self.request_id,
            )
            self.record_count = 1
            return Response(serialize_feature(feature), status=201)

        return self._run_idempotent_post(request, "catalog:create_feature", _create)


class InternalFeatureDetailView(InternalCatalogView):
    http_method_names = ["patch", "delete"]

    def patch(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        serializer = InternalFeaturePatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        feature = update_feature(
            code,
            serializer.validated_data,
            if_unmodified_since=request.META.get("HTTP_IF_UNMODIFIED_SINCE"),
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        self.record_count = 1
        return Response(serialize_feature(feature))

    def delete(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        delete_feature(
            code,
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        return Response(status=204)


class InternalPlanListView(InternalCatalogView):
    http_method_names = ["get", "head", "post"]

    def get(self, request: Request) -> Response:
        items = list_internal_plans()
        self.record_count = len(items)
        return Response({"items": items})

    def post(self, request: Request) -> Response:
        def _create() -> Response:
            serializer = InternalPlanWriteSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            plan = create_plan(
                serializer.validated_data,
                actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
                actor_ref=self._actor_ref(request),
                request_id=self.request_id,
            )
            self.record_count = 1
            return Response(serialize_plan(plan), status=201)

        return self._run_idempotent_post(request, "catalog:create_plan", _create)


class InternalPlanDetailView(InternalCatalogView):
    http_method_names = ["patch", "delete"]

    def patch(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        serializer = InternalPlanPatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        plan = update_plan(
            code,
            serializer.validated_data,
            if_unmodified_since=request.META.get("HTTP_IF_UNMODIFIED_SINCE"),
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        self.record_count = 1
        return Response(serialize_plan(plan))

    def delete(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        delete_plan(
            code,
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        return Response(status=204)


class InternalFaqListView(InternalCatalogView):
    http_method_names = ["get", "head", "post"]

    def get(self, request: Request) -> Response:
        items = list_internal_faqs()
        self.record_count = len(items)
        return Response({"items": items})

    def post(self, request: Request) -> Response:
        def _create() -> Response:
            serializer = InternalFaqWriteSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            faq = create_faq(
                serializer.validated_data,
                actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
                actor_ref=self._actor_ref(request),
                request_id=self.request_id,
            )
            self.record_count = 1
            return Response(serialize_faq(faq, include_published=True), status=201)

        return self._run_idempotent_post(request, "catalog:create_faq", _create)


class InternalFaqDetailView(InternalCatalogView):
    http_method_names = ["patch", "delete"]

    def patch(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        serializer = InternalFaqPatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        faq = update_faq(
            code,
            serializer.validated_data,
            if_unmodified_since=request.META.get("HTTP_IF_UNMODIFIED_SINCE"),
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        self.record_count = 1
        return Response(serialize_faq(faq, include_published=True))

    def delete(self, request: Request, code: str) -> Response:
        _validate_code_param(code)
        delete_faq(
            code,
            actor_type=CatalogChangeLog.ActorType.LUMINA_OS,
            actor_ref=self._actor_ref(request),
            request_id=self.request_id,
        )
        return Response(status=204)


# Re-export constant for tests
__all__ = [
    "PROBLEM_CONTENT_TYPE",
    "InternalFaqDetailView",
    "InternalFaqListView",
    "InternalFeatureDetailView",
    "InternalFeatureListView",
    "InternalPlanDetailView",
    "InternalPlanListView",
    "InternalProductView",
    "PublicFaqDetailView",
    "PublicFaqListView",
    "PublicFeatureDetailView",
    "PublicFeatureListView",
    "PublicParametersView",
    "PublicPlanDetailView",
    "PublicPlanListView",
    "PublicProductView",
]
