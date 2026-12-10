"""Commercial product profile of `/internal/commercial/v1/profile` (contract 1.1.0).

Every value comes from the catalog records Lúmina OS edits (`ProductProfile` and
`ProductTechnicalProfile`, mikairo-back ADR 0017), plus `APP_NAME`. An empty record is served
as `null` or an empty list; this module never supplies a product value itself.
"""

from typing import Any

from django.conf import settings
from django.utils import timezone

from catalog.models import DeployEnvironment, SurfaceKind
from catalog.selectors.catalog import (
    get_or_create_product_profile,
    get_or_create_technical_profile,
)

PROFILE_LOCALES = ("es", "en")
URL_KIND_BY_SURFACE: dict[str, str] = {
    SurfaceKind.APP.value: "app_url",
    SurfaceKind.API_DOCS.value: "docs_url",
    SurfaceKind.API.value: "api_url",
}


def product_slug() -> str:
    """Contract `product` identifier, the first part of the `<product>:<env>` audience."""
    return str(settings.INTERNAL_COMMERCIAL_AUDIENCE).split(":", 1)[0]


def _localized(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    for locale in PROFILE_LOCALES:
        text = str(value.get(locale) or "").strip()
        if text:
            return text
    return None


def _clip(text: str | None, max_length: int) -> str | None:
    return text[:max_length] if text else None


def _value_proposition(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    parts = [_localized(value.get("headline")), _localized(value.get("subheadline"))]
    texts = [part.rstrip(".") for part in parts if part]
    return ". ".join(texts) + "." if texts else None


def _environments(surfaces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for name in DeployEnvironment.values:
        urls: dict[str, str | None] = dict.fromkeys(URL_KIND_BY_SURFACE.values())
        for surface in surfaces:
            key = URL_KIND_BY_SURFACE.get(str(surface.get("kind")))
            if surface.get("environment") == name and key and urls[key] is None:
                urls[key] = surface.get("url")
        if any(urls.values()):
            rows.append({"name": name, **urls})
    return rows


def _links(technical: Any) -> list[dict[str, Any]]:
    repositories = [
        {"kind": "repository", "label": repo["name"], "url": repo["url"]}
        for repo in technical.repositories
    ]
    return [dict(link) for link in technical.links] + repositories


def build_profile() -> dict[str, Any]:
    """The contract's `ProductProfile` body."""
    product = get_or_create_product_profile()
    technical = get_or_create_technical_profile()
    return {
        "product": product_slug(),
        "display_name": _clip(settings.APP_NAME, 120),
        "summary": _clip(_localized(product.summary), 1000),
        "value_proposition": _clip(_value_proposition(product.value_proposition), 2000),
        "commercial_status": technical.commercial_status,
        "in_production": technical.in_production,
        "launched_on": technical.launched_on.isoformat() if technical.launched_on else None,
        "environments": _environments(technical.surfaces),
        "clients": [dict(client) for client in technical.clients],
        "links": _links(technical),
        "generated_at": timezone.now().isoformat().replace("+00:00", "Z"),
    }
