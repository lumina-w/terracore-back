"""Tests for the public read-only catalog API (`/api/v1/public/*`)."""

import uuid

import pytest
from django.conf import settings
from django.core.management import call_command
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.constants import LEGAL_DOCUMENT_VERSIONS
from billing.services import CANCELLATION_NOTICE_DAYS, PAID_PERIOD_DAYS
from catalog.models import (
    CatalogFaq,
    CatalogFeature,
    CatalogPlan,
    FeatureStatus,
    PlanStatus,
)
from core.models import TRIAL_DAYS
from tests.catalog_fixtures import PUBLIC_BASE

pytestmark = pytest.mark.django_db


def test_public_product_bilingual_and_lang_resolution():
    call_command("seed_catalog")
    client = APIClient()

    res_all = client.get(f"{PUBLIC_BASE}/product")
    assert res_all.status_code == 200
    assert "ETag" in res_all
    assert "public" in res_all["Cache-Control"]
    body = res_all.json()
    assert body["name"] == settings.APP_NAME
    assert isinstance(body["tagline"], dict)
    assert set(body["tagline"]) == {"es", "en"}
    assert isinstance(body["value_proposition"]["headline"], dict)

    res_es = client.get(f"{PUBLIC_BASE}/product", {"lang": "es"})
    assert res_es.status_code == 200
    assert isinstance(res_es.json()["tagline"], str)
    assert isinstance(res_es.json()["value_proposition"]["headline"], str)

    res_bad = client.get(f"{PUBLIC_BASE}/product", {"lang": "fr"})
    assert res_bad.status_code == 400
    assert res_bad["Content-Type"] == "application/problem+json"


def test_public_etag_returns_304_when_unchanged():
    call_command("seed_catalog")
    client = APIClient()

    first = client.get(f"{PUBLIC_BASE}/parameters")
    assert first.status_code == 200
    etag = first["ETag"]

    second = client.get(f"{PUBLIC_BASE}/parameters", HTTP_IF_NONE_MATCH=etag)
    assert second.status_code == 304
    assert second["ETag"] == etag


def test_public_features_filters_and_hides_deprecated():
    call_command("seed_catalog")
    CatalogFeature.objects.create(
        code="legacy_feature",
        category="legacy",
        status=FeatureStatus.DEPRECATED,
        is_highlighted=False,
        sort_order=999,
        name={"es": "Vieja", "en": "Old"},
        summary={"es": "Resumen", "en": "Summary"},
        description={"es": "Desc", "en": "Desc"},
    )
    client = APIClient()

    res = client.get(f"{PUBLIC_BASE}/features")
    assert res.status_code == 200
    codes = [item["code"] for item in res.json()["items"]]
    assert "animals" in codes
    assert "legacy_feature" not in codes

    res_hi = client.get(f"{PUBLIC_BASE}/features", {"highlighted": "true", "lang": "en"})
    assert res_hi.status_code == 200
    assert all(item["is_highlighted"] for item in res_hi.json()["items"])
    assert all(isinstance(item["name"], str) for item in res_hi.json()["items"])

    res_cat = client.get(f"{PUBLIC_BASE}/features", {"category": "livestock"})
    assert res_cat.status_code == 200
    assert [item["code"] for item in res_cat.json()["items"]] == ["animals", "animal_health"]

    res_dep_detail = client.get(f"{PUBLIC_BASE}/features/legacy_feature")
    assert res_dep_detail.status_code == 404

    res_detail = client.get(f"{PUBLIC_BASE}/features/animals", {"lang": "es"})
    assert res_detail.status_code == 200
    assert res_detail.json()["code"] == "animals"


def test_public_plans_only_active_and_currency_filter():
    call_command("seed_catalog")
    CatalogPlan.objects.create(
        code="secret_draft",
        status=PlanStatus.DRAFT,
        name={"es": "Borrador", "en": "Draft"},
        description={"es": "Desc", "en": "Desc"},
        pricing_mode="paid",
        limits=[],
        cta_label={"es": "Pronto", "en": "Soon"},
    )
    client = APIClient()

    res = client.get(f"{PUBLIC_BASE}/plans", {"currency": "COP"})
    assert res.status_code == 200
    items = res.json()["items"]
    assert [p["code"] for p in items] == ["semilla", "profesional", "enterprise"]
    assert all(price["currency"] == "COP" for price in items[0]["prices"])
    # The advertised price is the one the app charges (billing.wompi_service).
    assert items[0]["prices"] == [
        {"currency": "COP", "interval": "month", "amount": "2500000.00", "launch_amount": None}
    ]
    assert items[1]["prices"][0]["amount"] == "5000000.00"
    assert items[2]["pricing_mode"] == "custom"
    assert items[2]["prices"] == []
    limits = {limit["key"]: limit["value"] for limit in items[0]["limits"]}
    assert limits == {"max_facilities": 1, "max_users": 5}
    assert {limit["key"]: limit["value"] for limit in items[2]["limits"]} == {
        "max_facilities": None,
        "max_users": None,
    }

    assert client.get(f"{PUBLIC_BASE}/plans/secret_draft").status_code == 404
    assert client.get(f"{PUBLIC_BASE}/plans/semilla").status_code == 200
    assert client.get(f"{PUBLIC_BASE}/plans/profesional").status_code == 200
    assert client.get(f"{PUBLIC_BASE}/plans", {"currency": "EUR"}).status_code == 400


def test_public_faqs_filters_and_hides_unpublished():
    call_command("seed_catalog")
    CatalogFaq.objects.create(
        code="internal_draft_faq",
        category="pricing",
        surfaces=["landing"],
        is_published=False,
        sort_order=99,
        question={"es": "Pregunta?", "en": "Question?"},
        answer={"es": "Respuesta", "en": "Answer"},
    )
    client = APIClient()

    res = client.get(f"{PUBLIC_BASE}/faqs", {"surface": "landing", "category": "offline"})
    assert res.status_code == 200
    items = res.json()["items"]
    assert [f["code"] for f in items] == ["works_offline"]
    assert "is_published" not in items[0]

    assert client.get(f"{PUBLIC_BASE}/faqs/internal_draft_faq").status_code == 404
    assert client.get(f"{PUBLIC_BASE}/faqs/works_offline").status_code == 200


def test_public_parameters_are_the_values_the_app_enforces():
    res = APIClient().get(f"{PUBLIC_BASE}/parameters")
    assert res.status_code == 200
    body = res.json()
    assert body["legal_versions"] == {
        "terms": LEGAL_DOCUMENT_VERSIONS["terminos"],
        "privacy": LEGAL_DOCUMENT_VERSIONS["privacidad"],
        "habeas_data": LEGAL_DOCUMENT_VERSIONS["habeas_data"],
    }
    assert body["billing"] == {
        "currency": "COP",
        "trial_days": TRIAL_DAYS,
        "billing_period_days": PAID_PERIOD_DAYS,
        "cancellation_notice_days": CANCELLATION_NOTICE_DAYS,
    }


def test_a_stale_session_token_does_not_block_the_public_catalog():
    """The app sends its Bearer token on every call; one of a gone session must not hide it."""
    token = AccessToken()
    token["user_id"] = str(uuid.uuid4())
    token["tenant_id"] = str(uuid.uuid4())
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    assert client.get("/api/v1/billing/status/").status_code == 401
    assert client.get(f"{PUBLIC_BASE}/plans").status_code == 200


def test_public_errors_are_problems():
    response = APIClient().get(f"{PUBLIC_BASE}/product", {"lang": "fr"})
    assert response.status_code == 400
    assert response["Content-Type"] == "application/problem+json"
    assert response.json()["code"] == "validation_error"
