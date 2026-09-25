import hashlib
import json
import time
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing.models import Payment, PaymentMethod
from core.models import Tenant

PAYMENT_METHOD_URL = "/api/v1/billing/payment-method/"
PAYMENTS_URL = "/api/v1/billing/payments/"
STATUS_URL = "/api/v1/billing/status/"
WEBHOOK_URL = "/api/v1/billing/webhook/"

WOMPI_TEST_SECRET = "test_events_secret"
# Rutas relativas a `data`, tal como las manda Wompi de verdad: el objeto
# signature del body las lista como "transaction.id", no "data.transaction.id".
WOMPI_PROPERTIES = ["transaction.id", "transaction.status"]


def _make_tenant_admin():
    tenant = Tenant.objects.create(name="BillingTest")
    user = User.objects.create_user(
        email="billing_admin@test.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _auth_client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.mark.django_db
class TestPaymentMethodSave:
    def test_post_creates_payment_method_returns_201(self):
        tenant, user = _make_tenant_admin()
        client = _auth_client(user)

        resp = client.post(
            PAYMENT_METHOD_URL,
            {
                "wompi_token": "tok_test_abc123",
                "last_four": "4242",
                "card_brand": "VISA",
            },
            format="json",
        )

        assert resp.status_code == 201
        assert resp.data["last_four"] == "4242"
        assert resp.data["card_brand"] == "VISA"
        assert PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_wompi_token_not_in_response(self):
        tenant, user = _make_tenant_admin()
        client = _auth_client(user)

        resp = client.post(
            PAYMENT_METHOD_URL,
            {
                "wompi_token": "tok_secret_never_expose",
                "last_four": "1234",
                "card_brand": "MASTERCARD",
            },
            format="json",
        )

        assert resp.status_code == 201
        assert "wompi_token" not in resp.data

    def test_post_requires_auth(self):
        resp = APIClient().post(
            PAYMENT_METHOD_URL,
            {
                "wompi_token": "tok",
                "last_four": "1234",
                "card_brand": "VISA",
            },
            format="json",
        )
        assert resp.status_code == 401


@pytest.mark.django_db
class TestPaymentMethodGet:
    def test_get_no_card_returns_404(self):
        _, user = _make_tenant_admin()
        resp = _auth_client(user).get(PAYMENT_METHOD_URL)
        assert resp.status_code == 404

    def test_get_returns_404_without_auth(self):
        resp = APIClient().get(PAYMENT_METHOD_URL)
        assert resp.status_code == 401

    def test_get_returns_method_after_save(self):
        tenant, user = _make_tenant_admin()
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token="tok_existing",
            last_four="9999",
            card_brand="AMEX",
        )
        resp = _auth_client(user).get(PAYMENT_METHOD_URL)
        assert resp.status_code == 200
        assert resp.data["last_four"] == "9999"


def _pending_payment(tenant, reference="TC-TEST-REF-1"):
    today = timezone.localdate()
    return Payment.objects.create(
        tenant=tenant,
        amount_in_cents=250_000_000,
        status=Payment.Status.PENDING,
        wompi_reference=reference,
        period_start=today,
        period_end=today + timedelta(days=30),
    )


def _tx_event(reference, status, tx_id="wompi-tx-1"):
    return {
        "event": "transaction.updated",
        "data": {
            "transaction": {"id": tx_id, "reference": reference, "status": status},
        },
    }


def _signed_post(body, secret=WOMPI_TEST_SECRET, properties=WOMPI_PROPERTIES, timestamp=None):
    """Postea al webhook firmándolo como lo hace Wompi de verdad.

    Wompi mete la firma DENTRO del body, en un objeto `signature` con
    properties (rutas relativas a `data`), checksum y timestamp, y repite el
    checksum en el header X-Event-Checksum. Se construye ese evento completo y
    se firma en vez de mockear verify_webhook_signature, para ejercitar el
    camino real.

    El checksum se calcula sobre los mismos bytes que se envían: la vista usa
    request.body (crudo) para la firma y request.data (parseado) para el
    payload, así que se serializa aquí y se postea ese string tal cual.
    """
    data = body.get("data", {})

    prop_values = ""
    for key in properties:
        val = data
        for segment in key.split("."):
            val = val.get(segment, "") if isinstance(val, dict) else ""
        prop_values += str(val)

    # Timestamp actual, no uno fijo: verify_webhook_signature rechaza eventos
    # fuera de la ventana anti-replay.
    if timestamp is None:
        timestamp = int(time.time())
    checksum = hashlib.sha256(f"{prop_values}{timestamp}{secret}".encode()).hexdigest()

    signed = {
        **body,
        "signature": {
            "properties": properties,
            "checksum": checksum,
            "timestamp": timestamp,
        },
        "timestamp": timestamp,
    }
    raw = json.dumps(signed)

    return APIClient().post(
        WEBHOOK_URL,
        data=raw,
        content_type="application/json",
        HTTP_X_EVENT_CHECKSUM=checksum,
    )


@pytest.mark.django_db
class TestWompiWebhookApproved:
    def test_marks_payment_approved(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        resp = _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        assert resp.status_code == 200
        payment.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        assert payment.wompi_transaction_id == "wompi-tx-1"

    def test_activates_tenant_and_advances_billing_date_30_days(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)
        today = timezone.localdate()

        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date == today + timedelta(days=30)

    def test_clears_trial_ends_at(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        tenant.trial_ends_at = timezone.now() + timedelta(days=5)
        tenant.save(update_fields=["trial_ends_at"])
        payment = _pending_payment(tenant)

        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        tenant.refresh_from_db()
        assert tenant.trial_ends_at is None


@pytest.mark.django_db
class TestWompiWebhookDeclined:
    def test_declined_marks_payment_and_tenant_past_due(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        resp = _signed_post(_tx_event(payment.wompi_reference, "DECLINED"))

        assert resp.status_code == 200
        payment.refresh_from_db()
        assert payment.status == Payment.Status.DECLINED
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_voided_is_treated_exactly_like_declined(self, settings):
        """views.py:183 agrupa DECLINED y VOIDED en el mismo `elif`.

        Son dos literales distintos en una tupla, así que se prueban por
        separado: quitar uno no haría fallar el test del otro.
        """
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        resp = _signed_post(_tx_event(payment.wompi_reference, "VOIDED"))

        assert resp.status_code == 200
        payment.refresh_from_db()
        assert payment.status == Payment.Status.DECLINED
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_declined_does_not_advance_billing_date(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        _signed_post(_tx_event(payment.wompi_reference, "DECLINED"))

        tenant.refresh_from_db()
        assert tenant.next_billing_date is None


@pytest.mark.django_db
class TestWompiWebhookOtherStatuses:
    def test_pending_status_changes_nothing(self, settings):
        """Un estado no terminal (PENDING) no toca el Payment ni el Tenant: el
        webhook espera al estado final. process_charge hace ahora lo mismo (ver
        test_billing_services.py::test_pending_is_not_terminal_and_changes_nothing),
        así que ambos caminos coinciden."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)
        original_status = tenant.billing_status

        resp = _signed_post(_tx_event(payment.wompi_reference, "PENDING"))

        assert resp.status_code == 200
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING
        tenant.refresh_from_db()
        assert tenant.billing_status == original_status
        assert tenant.next_billing_date is None

    def test_non_transaction_event_is_ignored(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        body = _tx_event(payment.wompi_reference, "APPROVED")
        body["event"] = "nequi_token.updated"
        resp = _signed_post(body)

        assert resp.status_code == 200
        assert resp.data["detail"] == "Evento ignorado."
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    def test_malformed_payload_returns_200_without_crashing(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        resp = _signed_post({"event": "transaction.updated", "data": {}})

        assert resp.status_code == 200
        assert resp.data["detail"] == "Payload inválido."

    def test_unknown_reference_returns_200(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        resp = _signed_post(_tx_event("TC-DOES-NOT-EXIST", "APPROVED"))

        assert resp.status_code == 200
        assert resp.data["detail"] == "Pago no encontrado."


@pytest.mark.django_db
class TestWompiWebhookSignature:
    def test_wrong_checksum_returns_400(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        # Firma con un secreto distinto: el checksum no cuadra.
        resp = _signed_post(
            _tx_event(payment.wompi_reference, "APPROVED"),
            secret="secreto-equivocado",
        )

        assert resp.status_code == 400
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    def test_tampered_status_is_rejected(self, settings):
        """Cambiar el status después de firmar debe invalidar el evento: es el
        ataque que la firma existe para frenar."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        body = _tx_event(payment.wompi_reference, "DECLINED")
        data = body["data"]

        prop_values = data["transaction"]["id"] + data["transaction"]["status"]
        timestamp = int(time.time())
        checksum = hashlib.sha256(
            f"{prop_values}{timestamp}{WOMPI_TEST_SECRET}".encode()
        ).hexdigest()

        # Firmado como DECLINED, pero se altera a APPROVED antes de enviar.
        body["data"]["transaction"]["status"] = "APPROVED"
        body["signature"] = {
            "properties": WOMPI_PROPERTIES,
            "checksum": checksum,
            "timestamp": timestamp,
        }
        resp = APIClient().post(
            WEBHOOK_URL,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_X_EVENT_CHECKSUM=checksum,
        )

        assert resp.status_code == 400
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    def test_stale_timestamp_is_rejected(self, settings):
        """Un evento válido reenviado horas después no debe renovar el plan."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        old = int(time.time()) - 3600  # una hora atrás
        resp = _signed_post(_tx_event(payment.wompi_reference, "APPROVED"), timestamp=old)

        assert resp.status_code == 400
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    def test_uppercase_checksum_is_accepted(self, settings):
        """Wompi ha mandado el hex en mayúsculas en algunos eventos."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        body = _tx_event(payment.wompi_reference, "APPROVED")
        data = body["data"]
        prop_values = data["transaction"]["id"] + data["transaction"]["status"]
        timestamp = int(time.time())
        checksum = (
            hashlib.sha256(f"{prop_values}{timestamp}{WOMPI_TEST_SECRET}".encode())
            .hexdigest()
            .upper()
        )

        body["signature"] = {
            "properties": WOMPI_PROPERTIES,
            "checksum": checksum,
            "timestamp": timestamp,
        }
        resp = APIClient().post(
            WEBHOOK_URL,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_X_EVENT_CHECKSUM=checksum,
        )

        assert resp.status_code == 200
        payment.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED

    def test_missing_secret_rejects_everything(self, settings):
        """Falla cerrado: sin WOMPI_EVENTS_SECRET no se acepta ningún webhook."""
        settings.WOMPI_EVENTS_SECRET = ""
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        resp = _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        assert resp.status_code == 400
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    def test_no_auth_header_accepted(self):
        """El webhook no debe exigir Authorization."""
        resp = APIClient().post(
            WEBHOOK_URL,
            data={"event": "transaction.updated"},
            format="json",
        )
        # 400 por firma ausente/ inválida, no 401: no requiere auth.
        assert resp.status_code != 401


@pytest.mark.django_db
class TestBillingStatus:
    def test_status_includes_billing_fields(self):
        _, user = _make_tenant_admin()
        resp = _auth_client(user).get(STATUS_URL)

        assert resp.status_code == 200
        assert "billing_status" in resp.data
        assert "has_payment_method" in resp.data
        assert "next_billing_date" in resp.data
        assert "recent_payments" in resp.data
        assert isinstance(resp.data["recent_payments"], list)

    def test_status_has_payment_method_false_by_default(self):
        _, user = _make_tenant_admin()
        resp = _auth_client(user).get(STATUS_URL)
        assert resp.data["has_payment_method"] is False

    def test_status_card_fields_are_null_without_payment_method(self):
        _, user = _make_tenant_admin()
        resp = _auth_client(user).get(STATUS_URL)

        assert resp.status_code == 200
        assert resp.data["last_four"] is None
        assert resp.data["card_brand"] is None

    def test_status_includes_card_brand_and_last_four(self):
        tenant, user = _make_tenant_admin()
        PaymentMethod.objects.create(
            tenant=tenant, wompi_token="tok_test_status", last_four="4242", card_brand="VISA"
        )

        resp = _auth_client(user).get(STATUS_URL)

        assert resp.status_code == 200
        assert resp.data["has_payment_method"] is True
        assert resp.data["last_four"] == "4242"
        assert resp.data["card_brand"] == "VISA"
        assert "wompi_token" not in resp.data

    def test_status_card_fields_visible_to_non_admin(self):
        # `payment-method/` GET ya se los muestra a cualquier rol del tenant;
        # `status/` no debe ser más restrictivo ni más abierto que eso.
        tenant, _ = _make_tenant_admin()
        operator = User.objects.create_user(
            email="billing_operator@test.co",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
        PaymentMethod.objects.create(
            tenant=tenant, wompi_token="tok_test_op", last_four="1111", card_brand="MASTERCARD"
        )

        resp = _auth_client(operator).get(STATUS_URL)

        assert resp.status_code == 200
        assert resp.data["last_four"] == "1111"
        assert resp.data["card_brand"] == "MASTERCARD"

    def test_status_card_fields_never_leak_another_tenant(self):
        _, user = _make_tenant_admin()
        other = Tenant.objects.create(name="OtherBilling")
        PaymentMethod.objects.create(
            tenant=other, wompi_token="tok_other", last_four="9999", card_brand="AMEX"
        )

        resp = _auth_client(user).get(STATUS_URL)

        assert resp.data["has_payment_method"] is False
        assert resp.data["last_four"] is None
        assert resp.data["card_brand"] is None

    def test_status_requires_auth(self):
        resp = APIClient().get(STATUS_URL)
        assert resp.status_code == 401
