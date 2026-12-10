"""Write services for the product catalog (mikairo-back ADR 0016)."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import parse_http_date_safe

from catalog.errors import ApiError, ErrorCode
from catalog.models import (
    CatalogChangeLog,
    CatalogFaq,
    CatalogFeature,
    CatalogPlan,
    CatalogPlanFeature,
    CatalogPlanPrice,
    ProductProfile,
    ProductTechnicalProfile,
)
from catalog.selectors.catalog import (
    get_or_create_product_profile,
    get_or_create_technical_profile,
)
from catalog.services.rebuild import schedule_catalog_rebuild


def check_unmodified_since(instance: Any, header: str | None) -> None:
    """Raise 409 conflict when If-Unmodified-Since is older than instance.updated_at."""
    if not header:
        return
    raw = header.strip()
    if not raw:
        return
    parsed_dt = parse_datetime(raw)
    if parsed_dt is not None:
        if timezone.is_naive(parsed_dt):
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                "If-Unmodified-Since must include a timezone offset.",
            )
        if instance.updated_at > parsed_dt:
            raise ApiError(409, ErrorCode.STALE_UPDATE, "Resource was modified concurrently.")
        return
    timestamp = parse_http_date_safe(raw)
    if timestamp is None:
        raise ApiError(
            400,
            ErrorCode.VALIDATION_ERROR,
            "Invalid If-Unmodified-Since header.",
        )
    if int(instance.updated_at.timestamp()) > timestamp:
        raise ApiError(409, ErrorCode.STALE_UPDATE, "Resource was modified concurrently.")


def _log_change(
    *,
    actor_type: str,
    actor_ref: str,
    resource_type: str,
    resource_code: str,
    action: str,
    request_id: str | None = None,
) -> None:
    CatalogChangeLog.objects.create(
        actor_type=actor_type,
        actor_ref=actor_ref[:64],
        resource_type=resource_type,
        resource_code=resource_code[:64],
        action=action,
        request_id=request_id or None,
    )


@transaction.atomic
def update_product_profile(
    data: dict[str, Any],
    *,
    if_unmodified_since: str | None = None,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> ProductProfile:
    profile = get_or_create_product_profile()
    profile = ProductProfile.objects.select_for_update().get(pk=profile.pk)
    check_unmodified_since(profile, if_unmodified_since)

    writable = (
        "availability",
        "waitlist_url",
        "support_email",
        "contact_whatsapp",
        "tagline",
        "summary",
        "value_proposition",
        "announcement",
    )
    for field in writable:
        if field in data:
            setattr(profile, field, data[field])
    profile.save()
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="product",
        resource_code=profile.slug,
        action=CatalogChangeLog.Action.UPDATE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()
    return profile


TECHNICAL_FIELDS = (
    "commercial_status",
    "in_production",
    "launched_on",
    "surfaces",
    "repositories",
    "stack",
    "clients",
    "links",
)


def _check_repository_references(profile: ProductTechnicalProfile) -> None:
    known = {repo["code"] for repo in profile.repositories}
    errors: dict[str, list[dict[str, str]]] = {}
    for field in ("surfaces", "stack"):
        for index, item in enumerate(getattr(profile, field)):
            ref = item.get("repository")
            if ref is not None and ref not in known:
                errors[f"{field}[{index}].repository"] = [
                    {"code": "unknown_repository", "message": f"No repository {ref!r}."}
                ]
    if errors:
        raise ApiError(
            400, ErrorCode.VALIDATION_ERROR, "Unknown repository reference.", errors=errors
        )


@transaction.atomic
def update_technical_profile(
    data: dict[str, Any],
    *,
    if_unmodified_since: str | None = None,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> ProductTechnicalProfile:
    profile = get_or_create_technical_profile()
    profile = ProductTechnicalProfile.objects.select_for_update().get(pk=profile.pk)
    check_unmodified_since(profile, if_unmodified_since)
    for field in TECHNICAL_FIELDS:
        if field in data:
            value = data[field]
            if isinstance(value, list):
                value = [dict(item) for item in value]
            setattr(profile, field, value)
    _check_repository_references(profile)
    profile.save()
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="technical",
        resource_code=profile.singleton_key,
        action=CatalogChangeLog.Action.UPDATE,
        request_id=request_id,
    )
    return profile


@transaction.atomic
def create_feature(
    data: dict[str, Any],
    *,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> CatalogFeature:
    try:
        feature = CatalogFeature.objects.create(
            code=data["code"],
            category=data["category"],
            status=data["status"],
            is_highlighted=data.get("is_highlighted", False),
            sort_order=data.get("sort_order", 100),
            name=data["name"],
            summary=data["summary"],
            description=data["description"],
            docs_path=data.get("docs_path"),
        )
    except IntegrityError as exc:
        raise ApiError(409, "duplicate_code", f"Feature '{data['code']}' already exists.") from exc
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="feature",
        resource_code=feature.code,
        action=CatalogChangeLog.Action.CREATE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()
    return feature


@transaction.atomic
def update_feature(
    code: str,
    data: dict[str, Any],
    *,
    if_unmodified_since: str | None = None,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> CatalogFeature:
    feature = CatalogFeature.objects.select_for_update().filter(code=code).first()
    if feature is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, f"Feature '{code}' not found.")
    check_unmodified_since(feature, if_unmodified_since)

    writable = (
        "category",
        "status",
        "is_highlighted",
        "sort_order",
        "name",
        "summary",
        "description",
        "docs_path",
    )
    for field in writable:
        if field in data:
            setattr(feature, field, data[field])
    feature.save()
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="feature",
        resource_code=feature.code,
        action=CatalogChangeLog.Action.UPDATE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()
    return feature


@transaction.atomic
def delete_feature(
    code: str,
    *,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> None:
    feature = CatalogFeature.objects.select_for_update().filter(code=code).first()
    if feature is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, f"Feature '{code}' not found.")
    try:
        feature.delete()
    except ProtectedError as exc:
        raise ApiError(
            409,
            "feature_in_use",
            f"Feature '{code}' is referenced by one or more plans.",
        ) from exc
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="feature",
        resource_code=code,
        action=CatalogChangeLog.Action.DELETE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()


def _sync_plan_prices(plan: CatalogPlan, prices: list[dict[str, Any]]) -> None:
    seen: set[tuple[str, str]] = set()
    rows: list[CatalogPlanPrice] = []
    for item in prices:
        key = (item["currency"], item["interval"])
        if key in seen:
            raise ApiError(
                400,
                ErrorCode.VALIDATION_ERROR,
                f"Duplicate price entry for {item['currency']}/{item['interval']}.",
            )
        seen.add(key)
        rows.append(
            CatalogPlanPrice(
                plan=plan,
                currency=item["currency"],
                interval=item["interval"],
                amount=Decimal(str(item["amount"])),
                launch_amount=(
                    Decimal(str(item["launch_amount"]))
                    if item.get("launch_amount") is not None
                    else None
                ),
            )
        )
    plan.prices.all().delete()
    if rows:
        CatalogPlanPrice.objects.bulk_create(rows)


def _sync_plan_features(plan: CatalogPlan, feature_codes: list[str]) -> None:
    unique_codes = list(dict.fromkeys(feature_codes))
    features_by_code = {f.code: f for f in CatalogFeature.objects.filter(code__in=unique_codes)}
    missing = [code for code in unique_codes if code not in features_by_code]
    if missing:
        raise ApiError(
            400,
            ErrorCode.VALIDATION_ERROR,
            f"Unknown feature_codes: {', '.join(missing)}.",
            errors={
                "feature_codes": [
                    {"code": "unknown_feature", "message": f"Unknown feature code: {code}"}
                    for code in missing
                ]
            },
        )
    plan.plan_features.all().delete()
    links = [
        CatalogPlanFeature(plan=plan, feature=features_by_code[code], sort_order=idx)
        for idx, code in enumerate(unique_codes)
    ]
    if links:
        CatalogPlanFeature.objects.bulk_create(links)


@transaction.atomic
def create_plan(
    data: dict[str, Any],
    *,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> CatalogPlan:
    try:
        plan = CatalogPlan.objects.create(
            code=data["code"],
            status=data["status"],
            is_featured=data.get("is_featured", False),
            sort_order=data.get("sort_order", 100),
            name=data["name"],
            description=data["description"],
            badge=data.get("badge"),
            pricing_mode=data["pricing_mode"],
            limits=data["limits"],
            cta_label=data["cta_label"],
        )
    except IntegrityError as exc:
        raise ApiError(409, "duplicate_code", f"Plan '{data['code']}' already exists.") from exc
    _sync_plan_prices(plan, data["prices"])
    _sync_plan_features(plan, data["feature_codes"])
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="plan",
        resource_code=plan.code,
        action=CatalogChangeLog.Action.CREATE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()
    return CatalogPlan.objects.prefetch_related("prices", "plan_features__feature").get(pk=plan.pk)


@transaction.atomic
def update_plan(
    code: str,
    data: dict[str, Any],
    *,
    if_unmodified_since: str | None = None,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> CatalogPlan:
    plan = CatalogPlan.objects.select_for_update().filter(code=code).first()
    if plan is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, f"Plan '{code}' not found.")
    check_unmodified_since(plan, if_unmodified_since)

    writable = (
        "status",
        "is_featured",
        "sort_order",
        "name",
        "description",
        "badge",
        "pricing_mode",
        "limits",
        "cta_label",
    )
    for field in writable:
        if field in data:
            setattr(plan, field, data[field])
    if "prices" in data:
        _sync_plan_prices(plan, data["prices"])
    if "feature_codes" in data:
        _sync_plan_features(plan, data["feature_codes"])
    plan.save()
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="plan",
        resource_code=plan.code,
        action=CatalogChangeLog.Action.UPDATE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()
    return CatalogPlan.objects.prefetch_related("prices", "plan_features__feature").get(pk=plan.pk)


@transaction.atomic
def delete_plan(
    code: str,
    *,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> None:
    plan = CatalogPlan.objects.select_for_update().filter(code=code).first()
    if plan is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, f"Plan '{code}' not found.")
    plan.delete()
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="plan",
        resource_code=code,
        action=CatalogChangeLog.Action.DELETE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()


@transaction.atomic
def create_faq(
    data: dict[str, Any],
    *,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> CatalogFaq:
    try:
        faq = CatalogFaq.objects.create(
            code=data["code"],
            category=data["category"],
            surfaces=list(dict.fromkeys(data["surfaces"])),
            is_published=data.get("is_published", True),
            sort_order=data.get("sort_order", 100),
            question=data["question"],
            answer=data["answer"],
        )
    except IntegrityError as exc:
        raise ApiError(409, "duplicate_code", f"FAQ '{data['code']}' already exists.") from exc
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="faq",
        resource_code=faq.code,
        action=CatalogChangeLog.Action.CREATE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()
    return faq


@transaction.atomic
def update_faq(
    code: str,
    data: dict[str, Any],
    *,
    if_unmodified_since: str | None = None,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> CatalogFaq:
    faq = CatalogFaq.objects.select_for_update().filter(code=code).first()
    if faq is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, f"FAQ '{code}' not found.")
    check_unmodified_since(faq, if_unmodified_since)

    writable = ("category", "surfaces", "is_published", "sort_order", "question", "answer")
    for field in writable:
        if field in data:
            val = list(dict.fromkeys(data[field])) if field == "surfaces" else data[field]
            setattr(faq, field, val)
    faq.save()
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="faq",
        resource_code=faq.code,
        action=CatalogChangeLog.Action.UPDATE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()
    return faq


@transaction.atomic
def delete_faq(
    code: str,
    *,
    actor_type: str = CatalogChangeLog.ActorType.LUMINA_OS,
    actor_ref: str = "",
    request_id: str | None = None,
) -> None:
    faq = CatalogFaq.objects.select_for_update().filter(code=code).first()
    if faq is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, f"FAQ '{code}' not found.")
    faq.delete()
    _log_change(
        actor_type=actor_type,
        actor_ref=actor_ref,
        resource_type="faq",
        resource_code=code,
        action=CatalogChangeLog.Action.DELETE,
        request_id=request_id,
    )
    schedule_catalog_rebuild()


def format_http_datetime(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")
