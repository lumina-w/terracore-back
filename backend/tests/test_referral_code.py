"""Código de referido: catálogo, set-once, Google y copia en cada Payment."""

from unittest.mock import patch

import pytest
from django.contrib.admin.sites import site as admin_site
from rest_framework.test import APIClient

from accounts.models import User
from billing import services
from billing.models import Payment, PaymentMethod
from core.admin import ReferralCodeAdmin
from core.models import ReferralCode, Tenant

REGISTER_URL = "/api/v1/auth/register/"
GOOGLE_URL = "/api/v1/auth/google/"
REFERRAL_URL = "/api/v1/billing/referral/"
STATUS_URL = "/api/v1/billing/status/"
OUR_CLIENT = "terracore.apps.googleusercontent.com"

_REGISTER = {
    "email": "ref@owner.example.com",
    "password": "ValidPass1!",
    "full_name": "Ref Owner",
    "farm_name": "Finca Ref",
}


@pytest.fixture(autouse=True)
def _google_client(settings):
    settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [OUR_CLIENT]


@pytest.fixture
def seller(db):
    return ReferralCode.objects.create(code="DANI10", name="Dani Pérez")


@pytest.fixture
def other_seller(db):
    return ReferralCode.objects.create(code="LUZ20", name="Luz")


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def _google(email, referral_code=None, name="Ana Ruiz"):
    def _get(url, **kwargs):
        if "tokeninfo" in url:
            return _Resp({"aud": OUR_CLIENT, "email": email, "email_verified": "true"})
        return _Resp({"name": name})

    body = {"access_token": "t"}
    if referral_code is not None:
        body["referral_code"] = referral_code
    with patch("accounts.serializers.http_requests.get", _get):
        return APIClient().post(GOOGLE_URL, body, format="json")


def _admin(code=None, role=User.Role.ADMIN, email="adm@ref.co"):
    tenant = Tenant.objects.create(name="T", referral_code=code)
    user = User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=role, is_active=True
    )
    return tenant, user


def _client(user):
    from accounts.serializers import CustomTokenObtainPairSerializer

    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.mark.django_db
class TestManualRegister:
    def test_valid_code_is_saved(self, seller):
        resp = APIClient().post(REGISTER_URL, {**_REGISTER, "referral_code": "DANI10"})
        assert resp.status_code == 201
        assert Tenant.objects.get(name="Finca Ref").referral_code == "DANI10"

    def test_lowercase_and_spaces_are_normalized(self, seller):
        resp = APIClient().post(REGISTER_URL, {**_REGISTER, "referral_code": "  dani10 "})
        assert resp.status_code == 201
        assert Tenant.objects.get(name="Finca Ref").referral_code == "DANI10"

    def test_unknown_code_is_rejected_without_orphan_tenant(self, seller):
        resp = APIClient().post(REGISTER_URL, {**_REGISTER, "referral_code": "NOPE"})
        assert resp.status_code == 400
        assert resp.data["errors"]["referral_code"] == ["Código de referido inválido."]
        assert not Tenant.objects.filter(name="Finca Ref").exists()
        assert not User.objects.filter(email=_REGISTER["email"]).exists()

    def test_inactive_code_is_rejected_with_same_message(self, seller):
        seller.is_active = False
        seller.save()
        resp = APIClient().post(REGISTER_URL, {**_REGISTER, "referral_code": "DANI10"})
        assert resp.status_code == 400
        assert resp.data["errors"]["referral_code"] == ["Código de referido inválido."]
        assert not Tenant.objects.filter(name="Finca Ref").exists()

    def test_without_code_still_registers(self, seller):
        resp = APIClient().post(REGISTER_URL, {**_REGISTER, "referral_code": ""})
        assert resp.status_code == 201
        assert Tenant.objects.get(name="Finca Ref").referral_code is None


@pytest.mark.django_db
class TestGoogleSignup:
    def test_new_user_with_code(self, seller):
        resp = _google("new@g.com", "dani10")
        assert resp.status_code == 200
        assert resp.data["is_new_user"] is True
        assert User.objects.get(email="new@g.com").tenant.referral_code == "DANI10"

    def test_new_user_without_code(self, seller):
        resp = _google("new@g.com")
        assert resp.status_code == 200
        assert User.objects.get(email="new@g.com").tenant.referral_code is None

    def test_new_user_with_invalid_code_creates_nothing(self, seller):
        resp = _google("new@g.com", "NOPE")
        assert resp.status_code == 400
        assert not User.objects.filter(email="new@g.com").exists()
        assert Tenant.objects.count() == 0

    def test_existing_user_ignores_code(self, seller):
        tenant, _ = _admin(email="old@g.com")
        resp = _google("old@g.com", "DANI10")
        assert resp.status_code == 200
        assert resp.data["is_new_user"] is False
        tenant.refresh_from_db()
        assert tenant.referral_code is None

    def test_existing_user_ignores_invalid_code(self, seller):
        _admin(email="old@g.com")
        assert _google("old@g.com", "NOPE").status_code == 200


@pytest.mark.django_db
class TestReferralEndpoint:
    def test_admin_sets_code(self, seller):
        tenant, user = _admin()
        resp = _client(user).post(REFERRAL_URL, {"referral_code": " dani10"})
        assert resp.status_code == 200
        assert resp.data["referral_code"] == "DANI10"
        assert "detail" in resp.data
        tenant.refresh_from_db()
        assert tenant.referral_code == "DANI10"

    def test_non_admin_forbidden(self, seller):
        tenant, _ = _admin()
        operator = User.objects.create_user(
            email="op@ref.co", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
        )
        resp = _client(operator).post(REFERRAL_URL, {"referral_code": "DANI10"})
        assert resp.status_code == 403
        tenant.refresh_from_db()
        assert tenant.referral_code is None

    def test_anonymous_unauthorized(self, seller):
        assert APIClient().post(REFERRAL_URL, {"referral_code": "DANI10"}).status_code == 401

    def test_invalid_code_400(self, seller):
        _, user = _admin()
        resp = _client(user).post(REFERRAL_URL, {"referral_code": "NOPE"})
        assert resp.status_code == 400
        assert resp.data["errors"]["referral_code"] == ["Código de referido inválido."]
        assert resp.data["detail"] == "Código de referido inválido."

    def test_empty_code_400(self, seller):
        _, user = _admin()
        assert _client(user).post(REFERRAL_URL, {"referral_code": " "}).status_code == 400

    def test_set_once_rejects_different_code(self, seller, other_seller):
        tenant, user = _admin(code="DANI10")
        resp = _client(user).post(REFERRAL_URL, {"referral_code": "LUZ20"})
        assert resp.status_code == 400
        assert resp.data["detail"] == "Tu cuenta ya tiene un código de referido."
        tenant.refresh_from_db()
        assert tenant.referral_code == "DANI10"

    def test_same_code_is_idempotent(self, seller):
        _, user = _admin(code="DANI10")
        resp = _client(user).post(REFERRAL_URL, {"referral_code": "dani10"})
        assert resp.status_code == 200
        assert resp.data["referral_code"] == "DANI10"

    def test_blocked_after_approved_payment(self, seller):
        tenant, user = _admin()
        _payment(tenant, Payment.Status.APPROVED)
        resp = _client(user).post(REFERRAL_URL, {"referral_code": "DANI10"})
        assert resp.status_code == 400
        tenant.refresh_from_db()
        assert tenant.referral_code is None

    def test_declined_payment_does_not_block(self, seller):
        tenant, user = _admin()
        _payment(tenant, Payment.Status.DECLINED)
        assert _client(user).post(REFERRAL_URL, {"referral_code": "DANI10"}).status_code == 200

    def test_tenant_comes_from_jwt_not_body(self, seller):
        mine, user = _admin()
        other = Tenant.objects.create(name="Otro")
        _client(user).post(REFERRAL_URL, {"referral_code": "DANI10", "tenant": str(other.pk)})
        other.refresh_from_db()
        mine.refresh_from_db()
        assert other.referral_code is None
        assert mine.referral_code == "DANI10"

    def test_throttled(self, seller):
        _, user = _admin()
        client = _client(user)
        statuses = [
            client.post(REFERRAL_URL, {"referral_code": "NOPE"}).status_code for _ in range(21)
        ]
        assert statuses[19] == 400
        assert statuses[20] == 429


def _payment(tenant, status, ref="TC-1", code=None):
    return Payment.objects.create(
        tenant=tenant,
        amount_in_cents=1_000_000,
        status=status,
        wompi_reference=ref,
        period_start="2026-10-01",
        period_end="2026-10-31",
        referral_code=code,
    )


@pytest.mark.django_db
class TestPaymentSnapshot:
    def _charge(self, tenant):
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token="tok",
            wompi_payment_source_id=3891,
            last_four="4242",
            card_brand="VISA",
        )
        with patch.object(
            services.wompi_service,
            "charge_payment_source",
            return_value={"id": "tx-1", "status": "APPROVED"},
        ):
            return services.process_charge(tenant)

    def test_payment_copies_tenant_code(self, seller):
        tenant, _ = _admin(code="DANI10")
        assert self._charge(tenant).referral_code == "DANI10"

    def test_snapshot_survives_later_change(self, seller):
        tenant, _ = _admin(code="DANI10")
        payment = self._charge(tenant)
        Tenant.objects.filter(pk=tenant.pk).update(referral_code="LUZ20")
        payment.refresh_from_db()
        assert payment.referral_code == "DANI10"

    def test_payment_without_code_is_null(self):
        tenant, _ = _admin()
        assert self._charge(tenant).referral_code is None


@pytest.mark.django_db
class TestStatusFlags:
    def test_without_code_is_editable(self):
        _, user = _admin()
        data = _client(user).get(STATUS_URL).data
        assert data["referral_code"] is None
        assert data["referral_editable"] is True

    def test_with_code_is_not_editable_and_hides_seller_name(self, seller):
        _, user = _admin(code="DANI10")
        resp = _client(user).get(STATUS_URL)
        assert resp.data["referral_code"] == "DANI10"
        assert resp.data["referral_editable"] is False
        assert "Dani" not in resp.content.decode()

    def test_approved_payment_closes_edition(self):
        tenant, user = _admin()
        _payment(tenant, Payment.Status.APPROVED)
        assert _client(user).get(STATUS_URL).data["referral_editable"] is False

    def test_pending_payment_keeps_edition_open(self):
        tenant, user = _admin()
        _payment(tenant, Payment.Status.PENDING)
        assert _client(user).get(STATUS_URL).data["referral_editable"] is True


@pytest.mark.django_db
class TestAdminColumns:
    def test_clients_and_approved_payments(self, seller):
        tenant, _ = _admin(code="DANI10")
        _payment(tenant, Payment.Status.APPROVED, "TC-A", "DANI10")
        _payment(tenant, Payment.Status.APPROVED, "TC-B", "DANI10")
        _payment(tenant, Payment.Status.DECLINED, "TC-C", "DANI10")
        _payment(tenant, Payment.Status.APPROVED, "TC-D", "LUZ20")
        model_admin = ReferralCodeAdmin(ReferralCode, admin_site)
        assert model_admin.usage_count(seller) == 1
        assert model_admin.approved_payments(seller) == "2 pago(s), $20,000 COP"

    def test_payment_admin_searches_and_filters_by_code(self):
        from billing.models import Payment as P

        model_admin = admin_site._registry[P]
        assert "referral_code" in model_admin.search_fields
        assert "referral_code" in model_admin.list_filter
        assert "referral_code" in model_admin.list_display


@pytest.mark.django_db
class TestConsoleShowsReferral:
    def test_tenant_detail_shows_code_and_per_payment_code(self, seller):
        from django.test import Client
        from django.urls import reverse

        tenant, _ = _admin(code="DANI10")
        _payment(tenant, Payment.Status.APPROVED, "TC-X", "DANI10")
        root = User.objects.create_user(
            email="root@a.com", password="Pass1234!", is_staff=True, is_superuser=True
        )
        client = Client()
        client.force_login(root)
        html = client.get(reverse("console:tenant-detail", args=[tenant.pk])).content.decode()
        assert "Código de referido" in html
        assert html.count("DANI10") >= 2
