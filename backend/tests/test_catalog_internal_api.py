"""Tests for internal Lúmina OS catalog management API (`/internal/catalog/v1/*`)."""

import uuid
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from catalog.models import CatalogChangeLog, CatalogFeature, CatalogPlan
from catalog.services.rebuild import fire_rebuild_webhooks
from commercial.models import InternalAccessLog
from tests.catalog_fixtures import INTERNAL_BASE, PUBLIC_BASE

pytestmark = pytest.mark.django_db


def test_disabled_by_default_returns_404(settings):
    settings.INTERNAL_CATALOG_API_ENABLED = False
    res = APIClient().get(f"{INTERNAL_BASE}/product")
    assert res.status_code == 404


def test_auth_and_scopes_fail_closed(internal_catalog_api, make_catalog_token):
    client = APIClient()
    # Missing bearer token
    assert client.get(f"{INTERNAL_BASE}/product").status_code == 401

    # Private network mode requires hop header
    internal_catalog_api.INTERNAL_COMMERCIAL_EDGE = "private-network"
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {make_catalog_token()}")
    assert client.get(f"{INTERNAL_BASE}/product").status_code == 401
    res_ok = client.get(f"{INTERNAL_BASE}/product", HTTP_X_TERRACORE_INTERNAL_HOP="1")
    assert res_ok.status_code == 200

    # Read-only scope cannot write
    internal_catalog_api.INTERNAL_COMMERCIAL_EDGE = "cloudflare-access"
    read_token = make_catalog_token(scope="catalog:read")
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {read_token}")
    res_forbidden = client.patch(
        f"{INTERNAL_BASE}/product",
        data={"availability": "beta"},
        format="json",
    )
    assert res_forbidden.status_code == 403
    assert res_forbidden["Content-Type"] == "application/problem+json"


def test_product_patch_and_optimistic_concurrency(internal_client):
    res = internal_client("GET", "/product")
    assert res.status_code == 200
    assert InternalAccessLog.objects.filter(path=f"{INTERNAL_BASE}/product").exists()

    patch_res = internal_client(
        "PATCH",
        "/product",
        data={
            "availability": "beta",
            "tagline": {"es": "Nuevo tagline", "en": "New tagline"},
        },
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["availability"] == "beta"
    assert CatalogChangeLog.objects.filter(resource_type="product", action="update").exists()

    # Stale If-Unmodified-Since returns 409
    stale = (timezone.now() - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    conflict = internal_client(
        "PATCH",
        "/product",
        data={"availability": "open"},
        headers={"HTTP_IF_UNMODIFIED_SINCE": stale},
    )
    assert conflict.status_code == 409

    # Unknown field rejected
    bad = internal_client("PATCH", "/product", data={"unknown_field": True})
    assert bad.status_code == 400


def test_feature_crud_idempotency_and_plan_protection(internal_client):
    idem_key = str(uuid.uuid4())
    payload = {
        "code": "smart_reminders",
        "category": "notifications",
        "status": "beta",
        "is_highlighted": True,
        "sort_order": 5,
        "name": {"es": "Recordatorios", "en": "Smart reminders"},
        "summary": {"es": "Resumen", "en": "Summary"},
        "description": {"es": "Detalle", "en": "Details"},
        "docs_path": "/guide/reminders",
    }
    first = internal_client(
        "POST",
        "/features",
        data=payload,
        headers={"HTTP_IDEMPOTENCY_KEY": idem_key},
    )
    assert first.status_code == 201

    # Same key + same payload replays 201 without duplicate error
    replay = internal_client(
        "POST",
        "/features",
        data=payload,
        headers={"HTTP_IDEMPOTENCY_KEY": idem_key},
    )
    assert replay.status_code == 201
    assert replay.json()["code"] == "smart_reminders"

    # Same key + different payload -> 409
    reused = internal_client(
        "POST",
        "/features",
        data={**payload, "code": "other_feature"},
        headers={"HTTP_IDEMPOTENCY_KEY": idem_key},
    )
    assert reused.status_code == 409

    # Create a plan referencing this feature
    plan_res = internal_client(
        "POST",
        "/plans",
        data={
            "code": "pro",
            "status": "active",
            "is_featured": True,
            "sort_order": 20,
            "name": {"es": "Pro", "en": "Pro"},
            "description": {"es": "Plan pro", "en": "Pro plan"},
            "badge": {"es": "Popular", "en": "Popular"},
            "pricing_mode": "paid",
            "prices": [
                {
                    "currency": "COP",
                    "interval": "month",
                    "amount": "29900.00",
                    "launch_amount": "19900.00",
                }
            ],
            "limits": [
                {
                    "key": "max_active_habits",
                    "value": None,
                    "value_type": "integer",
                    "label": {"es": "Ilimitados", "en": "Unlimited"},
                }
            ],
            "feature_codes": ["smart_reminders"],
            "cta_label": {"es": "Elegir Pro", "en": "Choose Pro"},
        },
    )
    assert plan_res.status_code == 201
    assert plan_res.json()["prices"][0]["amount"] == "29900.00"
    assert plan_res.json()["feature_codes"] == ["smart_reminders"]

    # Deleting a referenced feature returns 409
    del_blocked = internal_client("DELETE", "/features/smart_reminders")
    assert del_blocked.status_code == 409

    # Remove from plan, then delete feature
    unlink = internal_client("PATCH", "/plans/pro", data={"feature_codes": []})
    assert unlink.status_code == 200
    assert unlink.json()["feature_codes"] == []

    del_ok = internal_client("DELETE", "/features/smart_reminders")
    assert del_ok.status_code == 204
    assert not CatalogFeature.objects.filter(code="smart_reminders").exists()

    # Delete plan
    assert internal_client("DELETE", "/plans/pro").status_code == 204
    assert not CatalogPlan.objects.filter(code="pro").exists()


def test_faq_crud_and_public_visibility(internal_client):
    create = internal_client(
        "POST",
        "/faqs",
        data={
            "code": "billing_cycle",
            "category": "pricing",
            "surfaces": ["landing", "docs"],
            "is_published": False,
            "sort_order": 15,
            "question": {"es": "¿Cómo se cobra?", "en": "How is billing handled?"},
            "answer": {"es": "Mensual o anual.", "en": "Monthly or yearly."},
        },
    )
    assert create.status_code == 201
    assert APIClient().get(f"{PUBLIC_BASE}/faqs/billing_cycle").status_code == 404

    publish = internal_client("PATCH", "/faqs/billing_cycle", data={"is_published": True})
    assert publish.status_code == 200
    assert APIClient().get(f"{PUBLIC_BASE}/faqs/billing_cycle").status_code == 200

    assert internal_client("DELETE", "/faqs/billing_cycle").status_code == 204


def test_rebuild_webhook_triggers_only_https(
    settings, monkeypatch, django_capture_on_commit_callbacks
):
    import requests
    from django.core.cache import cache

    from catalog.services.rebuild import DEBOUNCE_CACHE_KEY, schedule_catalog_rebuild
    from catalog.tasks import trigger_catalog_rebuild

    settings.CATALOG_REBUILD_WEBHOOK_URLS = [
        "https://api.vercel.com/v1/integrations/deploy/prj_1/abc",
        "http://insecure.example.com/hook",
        "https://api.vercel.com/v1/integrations/deploy/prj_2/err",
        "https://api.vercel.com/v1/integrations/deploy/prj_3/boom",
    ]
    responses = [
        MagicMock(status_code=200),
        MagicMock(status_code=500),
        requests.ConnectionError("network down"),
    ]

    def fake_post(url, timeout=10):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr("catalog.services.rebuild.requests.post", fake_post)
    result = fire_rebuild_webhooks()
    assert result == {"ok": 1, "failed": 3}

    # Test debounced scheduling via Celery task
    cache.delete(DEBOUNCE_CACHE_KEY)
    apply_mock = MagicMock()
    monkeypatch.setattr("catalog.tasks.trigger_catalog_rebuild.apply_async", apply_mock)
    with django_capture_on_commit_callbacks(execute=True):
        schedule_catalog_rebuild()
        schedule_catalog_rebuild()  # debounced second call
    apply_mock.assert_called_once()

    # Calling task directly delegates to fire_rebuild_webhooks
    monkeypatch.setattr(
        "catalog.services.rebuild.requests.post",
        lambda url, timeout=10: MagicMock(status_code=200),
    )
    settings.CATALOG_REBUILD_WEBHOOK_URLS = [
        "https://api.vercel.com/v1/integrations/deploy/prj_1/abc"
    ]
    assert trigger_catalog_rebuild() == {"ok": 1, "failed": 0}


def test_edge_cases_updates_duplicates_and_concurrency_headers(internal_client):
    # Feature create, duplicate 409, patch, 404s
    feat_payload = {
        "code": "focus_presets",
        "category": "focus",
        "status": "available",
        "name": {"es": "Presets", "en": "Presets"},
        "summary": {"es": "Resumen", "en": "Summary"},
        "description": {"es": "Desc", "en": "Desc"},
    }
    assert internal_client("POST", "/features", data=feat_payload).status_code == 201
    assert internal_client("POST", "/features", data=feat_payload).status_code == 409
    patch_feat = internal_client(
        "PATCH",
        "/features/focus_presets",
        data={"status": "beta", "is_highlighted": True},
    )
    assert patch_feat.status_code == 200
    assert patch_feat.json()["status"] == "beta"
    assert internal_client("PATCH", "/features/no_such", data={"status": "beta"}).status_code == 404
    assert internal_client("DELETE", "/features/no_such").status_code == 404

    # Concurrency header errors: naive datetime, invalid string, stale HTTP-date
    assert (
        internal_client(
            "PATCH",
            "/features/focus_presets",
            data={"sort_order": 2},
            headers={"HTTP_IF_UNMODIFIED_SINCE": "2026-01-01T00:00:00"},
        ).status_code
        == 400
    )
    assert (
        internal_client(
            "PATCH",
            "/features/focus_presets",
            data={"sort_order": 2},
            headers={"HTTP_IF_UNMODIFIED_SINCE": "not-a-date"},
        ).status_code
        == 400
    )
    assert (
        internal_client(
            "PATCH",
            "/features/focus_presets",
            data={"sort_order": 2},
            headers={"HTTP_IF_UNMODIFIED_SINCE": "Wed, 21 Oct 2015 07:28:00 GMT"},
        ).status_code
        == 409
    )

    # Plan validation: duplicate prices, unknown feature_codes, duplicate plan code, 404s
    base_plan = {
        "code": "starter",
        "status": "draft",
        "name": {"es": "Inicio", "en": "Starter"},
        "description": {"es": "Desc", "en": "Desc"},
        "pricing_mode": "paid",
        "prices": [
            {"currency": "COP", "interval": "month", "amount": "10000.00", "launch_amount": None},
        ],
        "limits": [],
        "feature_codes": ["focus_presets"],
        "cta_label": {"es": "Ir", "en": "Go"},
    }
    dup_prices = {**base_plan, "prices": base_plan["prices"] * 2}
    assert internal_client("POST", "/plans", data=dup_prices).status_code == 400
    bad_feat = {**base_plan, "feature_codes": ["does_not_exist"]}
    assert internal_client("POST", "/plans", data=bad_feat).status_code == 400
    assert internal_client("POST", "/plans", data=base_plan).status_code == 201
    assert internal_client("POST", "/plans", data=base_plan).status_code == 409
    patch_plan = internal_client(
        "PATCH",
        "/plans/starter",
        data={
            "status": "active",
            "prices": [
                {
                    "currency": "USD",
                    "interval": "year",
                    "amount": "49.00",
                    "launch_amount": "39.00",
                }
            ],
        },
    )
    assert patch_plan.status_code == 200
    assert patch_plan.json()["prices"][0]["currency"] == "USD"
    assert internal_client("PATCH", "/plans/no_such", data={"status": "active"}).status_code == 404
    assert internal_client("DELETE", "/plans/no_such").status_code == 404

    # FAQ duplicate 409 and 404s
    faq_payload = {
        "code": "dup_faq",
        "category": "product",
        "surfaces": ["landing"],
        "question": {"es": "P?", "en": "Q?"},
        "answer": {"es": "R", "en": "A"},
    }
    assert internal_client("POST", "/faqs", data=faq_payload).status_code == 201
    assert internal_client("POST", "/faqs", data=faq_payload).status_code == 409
    assert internal_client("PATCH", "/faqs/no_such", data={"is_published": True}).status_code == 404
    assert internal_client("DELETE", "/faqs/no_such").status_code == 404


def test_seed_catalog_is_idempotent():
    call_command("seed_catalog")
    count_before = CatalogFeature.objects.count()
    call_command("seed_catalog")
    assert CatalogFeature.objects.count() == count_before
