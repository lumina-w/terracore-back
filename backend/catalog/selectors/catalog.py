"""Read queries and contract payload builders for the product catalog (mikairo-back ADR 0016)."""

import hashlib
import json
import platform
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

import django
import rest_framework
from django.conf import settings
from django.db import connection
from django.db.models import Prefetch

from accounts.constants import LEGAL_DOCUMENT_VERSIONS
from billing.services import CANCELLATION_NOTICE_DAYS, PAID_PERIOD_DAYS
from billing.wompi_service import CURRENCY
from catalog.models import (
    CatalogFaq,
    CatalogFeature,
    CatalogPlan,
    CatalogPlanFeature,
    CatalogPlanPrice,
    FeatureStatus,
    PlanStatus,
    ProductProfile,
    ProductTechnicalProfile,
)
from core.models import TRIAL_DAYS

VALID_LANGS = frozenset({"es", "en"})


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def resolve_localized(value: Any, lang: str | None) -> Any:
    """Resolve a {es, en} dict to a plain string when `lang` is set, else return {es, en}."""
    if value is None:
        return None
    if isinstance(value, dict):
        if lang is not None:
            return str(value.get(lang, ""))
        return {"es": str(value.get("es", "")), "en": str(value.get("en", ""))}
    return value


def _serialize_value_item(item: dict[str, Any], lang: str | None) -> dict[str, Any]:
    return {
        "code": item["code"],
        "title": resolve_localized(item["title"], lang),
        "description": resolve_localized(item["description"], lang),
    }


def _serialize_value_proposition(vp: dict[str, Any], lang: str | None) -> dict[str, Any]:
    return {
        "headline": resolve_localized(vp.get("headline", {"es": "", "en": ""}), lang),
        "subheadline": resolve_localized(vp.get("subheadline", {"es": "", "en": ""}), lang),
        "differentiators": [
            _serialize_value_item(item, lang) for item in vp.get("differentiators", [])
        ],
        "audiences": [_serialize_value_item(item, lang) for item in vp.get("audiences", [])],
    }


def _serialize_announcement(
    announcement: dict[str, Any] | None, lang: str | None
) -> dict[str, Any] | None:
    if announcement is None:
        return None
    return {
        "is_active": bool(announcement.get("is_active", False)),
        "text": resolve_localized(announcement.get("text", {"es": "", "en": ""}), lang),
        "cta_label": resolve_localized(announcement.get("cta_label"), lang),
        "cta_url": announcement.get("cta_url"),
    }


def serialize_product(profile: ProductProfile, *, lang: str | None = None) -> dict[str, Any]:
    return {
        "slug": profile.slug,
        "name": settings.APP_NAME,
        "availability": profile.availability,
        "waitlist_url": profile.waitlist_url,
        "app_url": settings.FRONTEND_URL,
        "docs_url": profile.docs_url,
        "support_email": profile.support_email,
        "contact_whatsapp": profile.contact_whatsapp,
        "supported_locales": list(profile.supported_locales),
        "tagline": resolve_localized(profile.tagline, lang),
        "summary": resolve_localized(profile.summary, lang),
        "value_proposition": _serialize_value_proposition(profile.value_proposition, lang),
        "announcement": _serialize_announcement(profile.announcement, lang),
        "updated_at": _iso(profile.updated_at),
    }


def serialize_feature(feature: CatalogFeature, *, lang: str | None = None) -> dict[str, Any]:
    return {
        "code": feature.code,
        "category": feature.category,
        "status": feature.status,
        "is_highlighted": feature.is_highlighted,
        "sort_order": feature.sort_order,
        "name": resolve_localized(feature.name, lang),
        "summary": resolve_localized(feature.summary, lang),
        "description": resolve_localized(feature.description, lang),
        "docs_path": feature.docs_path,
        "updated_at": _iso(feature.updated_at),
    }


def serialize_plan(
    plan: CatalogPlan,
    *,
    lang: str | None = None,
    currency: str | None = None,
) -> dict[str, Any]:
    prices_list: list[dict[str, Any]] = []
    for price in plan.prices.all():
        if currency is not None and price.currency != currency:
            continue
        prices_list.append(
            {
                "currency": price.currency,
                "interval": price.interval,
                "amount": _money(price.amount),
                "launch_amount": _money(price.launch_amount),
            }
        )
    limits_list = [
        {
            "key": limit["key"],
            "value": limit["value"],
            "value_type": limit["value_type"],
            "label": resolve_localized(limit["label"], lang),
        }
        for limit in plan.limits
    ]
    feature_codes = [link.feature.code for link in plan.plan_features.all()]
    return {
        "code": plan.code,
        "status": plan.status,
        "is_featured": plan.is_featured,
        "sort_order": plan.sort_order,
        "name": resolve_localized(plan.name, lang),
        "description": resolve_localized(plan.description, lang),
        "badge": resolve_localized(plan.badge, lang),
        "pricing_mode": plan.pricing_mode,
        "prices": prices_list,
        "limits": limits_list,
        "feature_codes": feature_codes,
        "cta_label": resolve_localized(plan.cta_label, lang),
        "updated_at": _iso(plan.updated_at),
    }


def serialize_faq(
    faq: CatalogFaq, *, lang: str | None = None, include_published: bool = False
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "code": faq.code,
        "category": faq.category,
        "surfaces": list(faq.surfaces),
        "sort_order": faq.sort_order,
        "question": resolve_localized(faq.question, lang),
        "answer": resolve_localized(faq.answer, lang),
        "updated_at": _iso(faq.updated_at),
    }
    if include_published:
        data["is_published"] = faq.is_published
    return data


def get_or_create_product_profile() -> ProductProfile:
    """Return the singleton ProductProfile, creating a default shell if absent."""
    profile, _ = ProductProfile.objects.get_or_create(
        singleton_key="default",
        defaults={
            "slug": settings.CATALOG_PRODUCT_SLUG,
            "docs_url": settings.CATALOG_DOCS_URL,
            "support_email": settings.SUPPORT_EMAIL,
            "tagline": {"es": settings.APP_NAME, "en": settings.APP_NAME},
            "summary": {"es": settings.APP_NAME, "en": settings.APP_NAME},
            "value_proposition": {
                "headline": {"es": settings.APP_NAME, "en": settings.APP_NAME},
                "subheadline": {"es": settings.APP_NAME, "en": settings.APP_NAME},
                "differentiators": [],
                "audiences": [],
            },
        },
    )
    return profile


def get_public_product(*, lang: str | None = None) -> dict[str, Any]:
    return serialize_product(get_or_create_product_profile(), lang=lang)


def list_public_features(
    *,
    lang: str | None = None,
    status: str | None = None,
    category: str | None = None,
    highlighted: bool | None = None,
) -> list[dict[str, Any]]:
    qs = CatalogFeature.objects.all()
    if status is not None:
        qs = qs.filter(status=status)
    else:
        qs = qs.exclude(status=FeatureStatus.DEPRECATED)
    if category is not None:
        qs = qs.filter(category=category)
    if highlighted is not None:
        qs = qs.filter(is_highlighted=highlighted)
    return [serialize_feature(feature, lang=lang) for feature in qs]


def get_public_feature(code: str, *, lang: str | None = None) -> dict[str, Any] | None:
    feature = (
        CatalogFeature.objects.exclude(status=FeatureStatus.DEPRECATED).filter(code=code).first()
    )
    if feature is None:
        return None
    return serialize_feature(feature, lang=lang)


def _plans_queryset():
    return CatalogPlan.objects.prefetch_related(
        Prefetch("prices", queryset=CatalogPlanPrice.objects.order_by("currency", "interval")),
        Prefetch(
            "plan_features",
            queryset=CatalogPlanFeature.objects.select_related("feature").order_by(
                "sort_order", "feature__code"
            ),
        ),
    )


def list_public_plans(
    *, lang: str | None = None, currency: str | None = None
) -> list[dict[str, Any]]:
    qs = _plans_queryset().filter(status=PlanStatus.ACTIVE)
    return [serialize_plan(plan, lang=lang, currency=currency) for plan in qs]


def get_public_plan(
    code: str, *, lang: str | None = None, currency: str | None = None
) -> dict[str, Any] | None:
    plan = _plans_queryset().filter(status=PlanStatus.ACTIVE, code=code).first()
    if plan is None:
        return None
    return serialize_plan(plan, lang=lang, currency=currency)


def list_public_faqs(
    *,
    lang: str | None = None,
    surface: str | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    qs = CatalogFaq.objects.filter(is_published=True)
    if category is not None:
        qs = qs.filter(category=category)
    faqs = list(qs)
    if surface is not None:
        faqs = [faq for faq in faqs if surface in faq.surfaces]
    return [serialize_faq(faq, lang=lang, include_published=False) for faq in faqs]


def get_public_faq(code: str, *, lang: str | None = None) -> dict[str, Any] | None:
    faq = CatalogFaq.objects.filter(is_published=True, code=code).first()
    if faq is None:
        return None
    return serialize_faq(faq, lang=lang, include_published=False)


def get_public_parameters() -> dict[str, Any]:
    """Facts the app enforces in code, published so landing and guide never restate them."""
    return {
        "legal_versions": {
            "terms": LEGAL_DOCUMENT_VERSIONS["terminos"],
            "privacy": LEGAL_DOCUMENT_VERSIONS["privacidad"],
            "habeas_data": LEGAL_DOCUMENT_VERSIONS["habeas_data"],
        },
        "billing": {
            "currency": CURRENCY,
            "trial_days": TRIAL_DAYS,
            "billing_period_days": PAID_PERIOD_DAYS,
            "cancellation_notice_days": CANCELLATION_NOTICE_DAYS,
        },
    }


def list_internal_features() -> list[dict[str, Any]]:
    return [serialize_feature(feature) for feature in CatalogFeature.objects.all()]


def list_internal_plans() -> list[dict[str, Any]]:
    return [serialize_plan(plan) for plan in _plans_queryset()]


def list_internal_faqs() -> list[dict[str, Any]]:
    return [serialize_faq(faq, include_published=True) for faq in CatalogFaq.objects.all()]


def compute_etag(payload: Any) -> str:
    """Compute a deterministic strong ETag from a JSON-serializable payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    return f'"{digest}"'


def get_or_create_technical_profile() -> ProductTechnicalProfile:
    """Return the singleton technical profile, creating an empty one if absent."""
    profile, _ = ProductTechnicalProfile.objects.get_or_create(singleton_key="default")
    return profile


def _postgres_version() -> str | None:
    if connection.vendor != "postgresql":
        return None
    connection.ensure_connection()
    number = int(cast(Any, connection).pg_version)
    return f"{number // 10000}.{number % 10000}"


def backend_runtime() -> dict[str, str | None]:
    """Versions this backend reports about itself, so nobody has to type them."""
    return {
        "python": platform.python_version(),
        "django": django.get_version(),
        "djangorestframework": rest_framework.VERSION,
        "postgresql": _postgres_version(),
    }


def serialize_technical(profile: ProductTechnicalProfile) -> dict[str, Any]:
    return {
        "commercial_status": profile.commercial_status,
        "in_production": profile.in_production,
        "launched_on": profile.launched_on.isoformat() if profile.launched_on else None,
        "surfaces": list(profile.surfaces),
        "repositories": list(profile.repositories),
        "stack": list(profile.stack),
        "clients": list(profile.clients),
        "links": list(profile.links),
        "runtime": backend_runtime(),
        "updated_at": _iso(profile.updated_at),
    }
