"""Internal commercial API for Lúmina OS (`/internal/commercial/v1/`)."""

import time
import uuid
from datetime import date, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.management import call_command
from django.db.models import ProtectedError
from rest_framework.test import APIClient

from accounts.models import User
from billing.models import Payment
from billing.wompi_service import PLAN_AMOUNTS_CENTS
from commercial.models import CommercialEvent, CommercialTombstone, InternalAccessLog
from commercial.services.activity import activity_counts, snapshot_day
from core.models import AuditEvent, Tenant

KID = "lumina-os-test"
BASE = "/internal/commercial/v1"
ALL_SCOPES = (
    "commercial.meta:read commercial.accounts:read commercial.events:read "
    "commercial.activity:read commercial.subscriptions:read commercial.payments:read"
)


@pytest.fixture(scope="module")
def signing_key():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def api(settings, signing_key):
    public = signing_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    settings.INTERNAL_COMMERCIAL_API_ENABLED = True
    settings.INTERNAL_COMMERCIAL_PUBLIC_KEYS = {KID: public.decode()}
    settings.INTERNAL_COMMERCIAL_AUDIENCE = "terracore:dev"
    settings.INTERNAL_COMMERCIAL_ISSUER = "lumina-os:dev"
    settings.INTERNAL_COMMERCIAL_EDGE = "private-network"
    client = APIClient()

    def get(path, scope=ALL_SCOPES, hop="1", token=None, **params):
        now = int(time.time())
        claims = {
            "iss": "lumina-os:dev",
            "aud": "terracore:dev",
            "scope": scope,
            "iat": now,
            "exp": now + 30,
            "jti": str(uuid.uuid4()),
        }
        token = token or jwt.encode(claims, signing_key, algorithm="EdDSA", headers={"kid": KID})
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if hop:
            headers["HTTP_X_TERRACORE_INTERNAL_HOP"] = hop
        response = client.get(BASE + path, params, **headers)
        response.token = token
        return response

    return get


@pytest.fixture
def tenant(db):
    return Tenant.objects.create(name="Finca Uno", plan="profesional")


def types(account_id):
    return list(
        CommercialEvent.objects.filter(account_id=account_id)
        .order_by("sequence")
        .values_list("type", flat=True)
    )


def test_meta_declares_the_billing_capabilities(api, tenant):
    response = api("/meta")
    assert response.status_code == 200
    body = response.json()
    assert body["product"] == "terracore"
    assert body["environment"] == "dev"
    assert set(body["capabilities"]) == {
        "accounts",
        "events",
        "activity",
        "profile",
        "plans",
        "subscriptions",
        "payments",
    }
    assert response["Cache-Control"] == "no-store"


def test_refuses_without_the_private_hop(api, tenant):
    response = api("/meta", hop=None)
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"
    assert response["Content-Type"] == "application/problem+json"


def test_refuses_a_replayed_assertion(api, tenant):
    first = api("/meta")
    assert first.status_code == 200
    assert api("/meta", token=first.token).json()["code"] == "replayed_token"


def test_refuses_a_missing_scope(api, tenant):
    response = api("/payments", scope="commercial.meta:read")
    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def test_is_not_served_while_disabled(api, settings, tenant):
    settings.INTERNAL_COMMERCIAL_API_ENABLED = False
    assert api("/meta").status_code == 404


def test_unknown_path_is_a_problem(api, tenant):
    response = api("/nothing")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_profile_comes_from_the_catalog_records(api, tenant):
    call_command("seed_catalog")
    body = api("/profile").json()
    assert body["product"] == "terracore"
    assert body["display_name"] == "TerraCore"
    assert body["summary"].startswith("Centraliza la gestión de tu finca")
    assert body["commercial_status"] is None
    assert body["environments"] == []


def test_accounts_are_organizations_without_personal_data(api, tenant):
    User.objects.create_user(
        email="admin@finca.co", password="x", tenant=tenant, role=User.Role.ADMIN
    )
    body = api("/accounts").json()
    [account] = body["data"]
    assert account["id"] == str(tenant.pk)
    assert account["account_type"] == "organization"
    assert account["status"] == "active"
    assert account["members_count"] == 1
    assert account["current_plan_code"] == "profesional"
    assert account["current_subscription_status"] == "trialing"
    assert account["display_name"] is None and account["contact"] is None
    assert "Finca" not in str(body) and "finca.co" not in str(body)


def test_accounts_page_by_cursor(api, db):
    for index in range(3):
        Tenant.objects.create(name=f"Finca {index}")
    first = api("/accounts", limit=2).json()
    assert len(first["data"]) == 2 and first["page"]["has_more"] is True
    second = api("/accounts", limit=2, cursor=first["page"]["next_cursor"]).json()
    assert len(second["data"]) == 1 and second["page"]["has_more"] is False
    ids = {row["id"] for row in first["data"] + second["data"]}
    assert len(ids) == 3
    assert api("/accounts", cursor="nope").json()["code"] == "invalid_cursor"


def test_plans_carry_list_prices_in_cop(api, tenant):
    plans = {plan["code"]: plan for plan in api("/plans").json()["data"]}
    assert plans["semilla"]["prices"] == [{"amount_minor": 250_000_000, "currency": "COP"}]
    assert plans["enterprise"]["custom_pricing"] is True
    assert plans["semilla"]["billing_interval"] == "day"
    assert plans["semilla"]["interval_count"] == 30


def test_subscription_of_a_paying_tenant(api, tenant):
    Payment.objects.create(
        tenant=tenant,
        amount_in_cents=500_000_000,
        status=Payment.Status.APPROVED,
        wompi_reference="ref-1",
        period_start=date(2026, 11, 1),
        period_end=date(2026, 12, 1),
    )
    tenant.billing_status = "active"
    tenant.save(update_fields=["billing_status"])
    [sub] = api("/subscriptions", account_id=str(tenant.pk)).json()["data"]
    assert sub["id"] == f"sub_{tenant.pk}"
    assert sub["status"] == "active"
    assert sub["billing_source"] == "provider"
    assert sub["price"] == {"amount_minor": 500_000_000, "currency": "COP"}
    assert sub["current_period_start"] == "2026-11-01T05:00:00Z"
    assert api("/subscriptions", status="trialing").json()["data"] == []
    assert api("/subscriptions", status="bogus").json()["code"] == "invalid_parameter"


def test_payments_map_status_and_failure(api, tenant):
    Payment.objects.create(
        tenant=tenant,
        amount_in_cents=500_000_000,
        status=Payment.Status.DECLINED,
        wompi_reference="ref-2",
        period_start=date(2026, 11, 1),
        period_end=date(2026, 12, 1),
    )
    [payment] = api("/payments").json()["data"]
    assert payment["status"] == "failed"
    assert payment["failure_code"] == "card_declined"
    assert payment["provider"] == "wompi"
    assert payment["currency"] == "COP"
    assert payment["paid_at"] is None
    assert api("/payments", status="succeeded").json()["data"] == []


def test_lifecycle_events(api, tenant):
    assert types(tenant.pk) == [
        "account.created",
        "subscription.created",
        "subscription.trial_started",
    ]
    before = Tenant.objects.get(pk=tenant.pk).updated_at
    tenant.billing_status = "active"
    tenant.save(update_fields=["billing_status"])
    assert Tenant.objects.get(pk=tenant.pk).updated_at > before
    tenant.plan = "enterprise"
    tenant.save()
    payment = Payment.objects.create(
        tenant=tenant,
        amount_in_cents=1,
        wompi_reference="ref-3",
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
    )
    payment.status = Payment.Status.APPROVED
    payment.save()
    tenant.billing_status = "cancelled"
    tenant.save()
    assert types(tenant.pk)[3:] == [
        "subscription.trial_ended",
        "subscription.activated",
        "subscription.plan_changed",
        "payment.succeeded",
        "subscription.canceled",
    ]
    events = api("/events").json()["data"]
    plan_changed = next(e for e in events if e["type"] == "subscription.plan_changed")
    assert plan_changed["data"]["previous"] == {
        "plan_code": "profesional",
        "price": {"amount_minor": PLAN_AMOUNTS_CENTS["profesional"], "currency": "COP"},
    }
    assert plan_changed["subject_id"] == f"sub_{tenant.pk}"


def test_events_page_and_expired_cursor(api, tenant):
    page = api("/events", limit=2).json()
    assert len(page["data"]) == 2 and page["page"]["has_more"] is True
    rest = api("/events", after=page["page"]["next_cursor"]).json()["data"]
    assert [e["type"] for e in rest] == ["subscription.trial_started"]
    assert api("/events", after="999").json()["code"] == "cursor_expired"
    assert api("/events", types="nope").json()["code"] == "invalid_parameter"


def test_a_tenant_with_payments_cannot_be_deleted(tenant):
    Payment.objects.create(
        tenant=tenant,
        amount_in_cents=1,
        wompi_reference="ref-4",
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
    )
    with pytest.raises(ProtectedError):
        tenant.delete()


def test_a_deleted_tenant_leaves_a_tombstone(api, tenant):
    pk = tenant.pk
    tenant.delete()
    assert CommercialTombstone.objects.filter(account_id=pk).exists()
    assert types(pk)[-1] == "account.erased"
    account = api(f"/accounts/{pk}").json()
    assert account["erased"] is True and account["status"] == "deleted"
    assert api(f"/accounts/{uuid.uuid4()}").json()["code"] == "not_found"


def test_activity_counts_people_from_the_audit_trail(api, tenant):
    user = User.objects.create_user(email="op@finca.co", password="x", tenant=tenant)
    User.objects.create_user(email="idle@finca.co", password="x", tenant=tenant)
    AuditEvent.objects.create(user=user, tenant=tenant, action="LOGIN")
    AuditEvent.objects.create(user=user, tenant=tenant, action="CREATE")
    AuditEvent.objects.create(tenant=tenant, action="LOGIN_FAILED")
    today = snapshot_day(date.today()).date
    counts = activity_counts(today)
    assert counts["registered_users"] == 2
    assert counts["active_users_1d"] == 1
    assert counts["active_accounts_30d"] == 1
    rows = api("/activity/daily", **{"from": today.isoformat(), "to": today.isoformat()}).json()
    assert rows["data"][0]["active_users_30d"] == 1
    far = (today - timedelta(days=200)).isoformat()
    too_long = api("/activity/daily", **{"from": far, "to": today.isoformat()})
    assert too_long.json()["code"] == "range_too_large"


def test_erasing_a_tenant_with_payments_keeps_them_under_an_opaque_id(api, tenant):
    from commercial.services.erasure import ERASED_NAME, erase_tenant
    from facilities.models import Facility

    user = User.objects.create_user(email="owner@erase.example.com", tenant=tenant)
    from finance.models import Worker

    farm = Facility.objects.create(tenant=tenant, name="Finca", type=Facility.Type.FARM)
    # Worker.facility is PROTECT: both go in the same erasure.
    Worker.objects.create(tenant=tenant, facility=farm, name="Jornalero")
    payment = Payment.objects.create(
        tenant=tenant,
        amount_in_cents=PLAN_AMOUNTS_CENTS["semilla"],
        status=Payment.Status.APPROVED,
        wompi_reference="ref-erase",
        referral_code="AMIGO",
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31),
    )
    tenant.billing_status = "active"
    tenant.save()

    erase_tenant(tenant)

    tenant.refresh_from_db()
    assert tenant.erased_at is not None and tenant.name == ERASED_NAME
    assert tenant.billing_status == "cancelled" and tenant.active is False
    assert not User.objects.filter(pk=user.pk).exists()
    assert not Facility.objects.filter(tenant=tenant).exists()
    assert not Worker.objects.filter(tenant=tenant).exists()
    payment.refresh_from_db()
    assert payment.tenant_id == tenant.pk and payment.referral_code is None
    assert types(tenant.pk)[-2:] == ["subscription.canceled", "account.erased"]
    assert api(f"/accounts/{tenant.pk}").json()["erased"] is True
    assert str(tenant.pk) not in {a["id"] for a in api("/accounts").json()["data"]}
    paid = {p["id"]: p for p in api("/payments").json()["data"]}
    assert paid[str(payment.pk)]["account_id"] == str(tenant.pk)


def test_erasing_a_tenant_without_payments_deletes_it(tenant):
    from commercial.services.erasure import erase_tenant

    pk = tenant.pk
    erase_tenant(tenant)
    assert not Tenant.objects.filter(pk=pk).exists()
    assert CommercialTombstone.objects.filter(account_id=pk).exists()


@pytest.mark.django_db
def test_a_refused_assertion_logs_the_kid_it_claims(api):
    """Standard 15.3 step 4: use of a retired key must be traceable."""
    retired = Ed25519PrivateKey.generate()
    now = int(time.time())
    claims = {"iss": "lumina-os:dev", "aud": "terracore:dev", "iat": now, "exp": now + 30}
    for kid in ("retired-2026", "evil\nkid" + "x" * 80):
        token = jwt.encode(
            {**claims, "jti": str(uuid.uuid4())}, retired, algorithm="EdDSA", headers={"kid": kid}
        )
        assert api("/meta", token=token).status_code == 401
    assert api("/meta", token="not-a-jwt").status_code == 401
    rows = list(InternalAccessLog.objects.order_by("id"))
    assert [(r.status, r.kid) for r in rows] == [
        (401, "retired-2026"),
        (401, "evilkid" + "x" * 57),
        (401, ""),
    ]
