import hashlib
import json
import logging
import time
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing import services, tasks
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


CARD_PAYLOAD = {
    "wompi_token": "tok_test_abc123",
    "last_four": "4242",
    "card_brand": "VISA",
    "acceptance_token": "acceptance-token",
    "accept_personal_auth": "personal-auth-token",
}


def _wompi_source_available(source_id=3891):
    """Wompi crea la fuente de pago y la deja usable. El detalle de esa llamada
    (cuerpo, estados, errores) lo cubre test_billing_payment_source.py."""
    return patch.object(
        services.wompi_service,
        "create_payment_source",
        return_value={"id": source_id, "status": "AVAILABLE"},
    )


@pytest.mark.django_db
class TestPaymentMethodSave:
    def test_post_creates_payment_method_returns_201(self):
        tenant, user = _make_tenant_admin()
        client = _auth_client(user)

        with _wompi_source_available():
            resp = client.post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")

        assert resp.status_code == 201
        assert resp.data["last_four"] == "4242"
        assert resp.data["card_brand"] == "VISA"
        assert PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_wompi_token_not_in_response(self):
        tenant, user = _make_tenant_admin()
        client = _auth_client(user)

        with _wompi_source_available():
            resp = client.post(
                PAYMENT_METHOD_URL,
                {
                    **CARD_PAYLOAD,
                    "wompi_token": "tok_secret_never_expose",
                    "last_four": "1234",
                    "card_brand": "MASTERCARD",
                },
                format="json",
            )

        assert resp.status_code == 201
        assert "wompi_token" not in resp.data
        assert "wompi_payment_source_id" not in resp.data

    def test_post_requires_auth(self):
        resp = APIClient().post(PAYMENT_METHOD_URL, CARD_PAYLOAD, format="json")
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
            wompi_payment_source_id=3891,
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
    """Postea al webhook firmándolo como lo documenta Wompi.

    El evento trae el `timestamp` en la raíz y un objeto `signature` con
    `properties` (rutas relativas a `data`) y `checksum`, y repite el checksum
    en el header X-Event-Checksum (docs.wompi.co/docs/colombia/eventos/). Se
    construye ese evento completo y se firma en vez de mockear
    verify_webhook_signature, para ejercitar el camino real. La firma en sí
    (ejemplo de la documentación incluido) la cubre test_wompi_signature.py.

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
        "signature": {"properties": properties, "checksum": checksum},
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
        """`services.apply_wompi_transaction` agrupa DECLINED y VOIDED en la misma rama.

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
        """A declined monthly charge keeps its due date, so the dispatcher retries it.

        A declined trial charge schedules the retry instead (see
        `TestFailedTrialChargeIsRetried`).
        """
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        due = timezone.localdate()
        tenant.billing_status = "active"
        tenant.trial_ends_at = None
        tenant.next_billing_date = due
        tenant.save(update_fields=["billing_status", "trial_ends_at", "next_billing_date"])
        payment = _pending_payment(tenant)

        _signed_post(_tx_event(payment.wompi_reference, "DECLINED"))

        tenant.refresh_from_db()
        assert tenant.next_billing_date == due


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
        body["signature"] = {"properties": WOMPI_PROPERTIES, "checksum": checksum}
        body["timestamp"] = timestamp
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
        """Un evento válido reenviado horas después no debe renovar el plan.

        También es lo que le pasa a un reintento de Wompi (30 minutos, 3 horas
        y 24 horas después, con el timestamp del evento original): por eso
        existe la consulta periódica (test_billing_polling.py)."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant)

        old = int(time.time()) - 3600  # una hora atrás
        resp = _signed_post(_tx_event(payment.wompi_reference, "APPROVED"), timestamp=old)

        assert resp.status_code == 400
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    def test_uppercase_checksum_is_accepted(self, settings):
        """El ejemplo de la documentación de Wompi trae el hex en mayúsculas."""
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

        body["signature"] = {"properties": WOMPI_PROPERTIES, "checksum": checksum}
        body["timestamp"] = timestamp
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
            tenant=tenant,
            wompi_token="tok_test_status",
            wompi_payment_source_id=3891,
            last_four="4242",
            card_brand="VISA",
        )

        resp = _auth_client(user).get(STATUS_URL)

        assert resp.status_code == 200
        assert resp.data["has_payment_method"] is True
        assert resp.data["last_four"] == "4242"
        assert resp.data["card_brand"] == "VISA"
        assert "wompi_token" not in resp.data

    def test_status_card_fields_hidden_from_non_admin(self):
        # `payment-method/` GET solo se los muestra al admin; `status/` no debe
        # ser más restrictivo ni más abierto que eso. El resto de roles y los
        # campos que conservan: test_billing_visibility.py.
        tenant, _ = _make_tenant_admin()
        operator = User.objects.create_user(
            email="billing_operator@test.co",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token="tok_test_op",
            wompi_payment_source_id=3891,
            last_four="1111",
            card_brand="MASTERCARD",
        )

        resp = _auth_client(operator).get(STATUS_URL)

        assert resp.status_code == 200
        assert resp.data["has_payment_method"] is True
        assert resp.data["last_four"] is None
        assert resp.data["card_brand"] is None

    def test_status_card_fields_never_leak_another_tenant(self):
        _, user = _make_tenant_admin()
        other = Tenant.objects.create(name="OtherBilling")
        PaymentMethod.objects.create(
            tenant=other,
            wompi_token="tok_other",
            wompi_payment_source_id=3891,
            last_four="9999",
            card_brand="AMEX",
        )

        resp = _auth_client(user).get(STATUS_URL)

        assert resp.data["has_payment_method"] is False
        assert resp.data["last_four"] is None
        assert resp.data["card_brand"] is None

    def test_status_requires_auth(self):
        resp = APIClient().get(STATUS_URL)
        assert resp.status_code == 401


def _card(tenant):
    return PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token="tok_test",
        wompi_payment_source_id=3891,
        last_four="4242",
        card_brand="VISA",
    )


def _wompi_charge_returns(status, tx_id="wompi-tx-1"):
    """Mockea solo la llamada de red: `process_charge` corre de verdad."""
    return patch.object(
        services.wompi_service,
        "charge_payment_source",
        return_value={"id": tx_id, "status": status},
    )


def _expired_trial_tenant():
    tenant = Tenant.objects.create(
        name="Prueba vencida",
        plan="semilla",
        billing_status="trial",
        active=True,
        trial_ends_at=timezone.now() - timedelta(days=1),
    )
    _card(tenant)
    return tenant


def _age(payment, days):
    """`created_at` es auto_now_add: se envejece con update()."""
    Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(days=days))


@pytest.mark.django_db
class TestPendingChargeIsNotRepeated:
    """Un cobro que Wompi deja PENDING no se repite antes de conocer su resultado.

    El tenant sigue en `trial` con la prueba vencida mientras el cobro está
    PENDING, así que `process_expired_trial` vuelve a tomarlo al día siguiente.
    Antes eso abría un segundo cobro por el mismo período.
    """

    def test_two_trial_runs_with_a_pending_charge_charge_once(self):
        tenant = _expired_trial_tenant()

        with _wompi_charge_returns("PENDING") as charge:
            first = tasks.process_expired_trial(str(tenant.id))
            second = tasks.process_expired_trial(str(tenant.id))

        assert charge.call_count == 1
        assert first["status"] == second["status"] == Payment.Status.PENDING
        assert Payment.objects.filter(tenant=tenant).count() == 1
        tenant.refresh_from_db()
        assert tenant.billing_status == "trial"

    def test_two_monthly_runs_with_a_pending_charge_charge_once(self):
        """La renovación mensual tampoco mueve `next_billing_date` hasta la
        aprobación, así que tenía el mismo doble cobro."""
        tenant = Tenant.objects.create(
            name="Mensual", billing_status="active", active=True, next_billing_date=date.today()
        )
        _card(tenant)

        with _wompi_charge_returns("PENDING") as charge:
            tasks.charge_single_tenant(str(tenant.id))
            tasks.charge_single_tenant(str(tenant.id))

        assert charge.call_count == 1
        assert Payment.objects.filter(tenant=tenant).count() == 1

    def test_approved_webhook_ends_the_trial_and_stops_retries(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)

        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        assert tenant.billing_status == "active"
        assert tenant.trial_ends_at is None
        assert tenant.next_billing_date == timezone.localdate() + timedelta(days=30)
        with _wompi_charge_returns("APPROVED") as charge:
            assert tasks.process_expired_trial(str(tenant.id))["skipped"] is True
        charge.assert_not_called()

    @pytest.mark.parametrize("final_status", ["DECLINED", "VOIDED", "ERROR"])
    def test_failed_webhook_marks_past_due_and_stops_retries(self, settings, final_status):
        """ERROR también es final: antes el webhook lo ignoraba y el pago se
        quedaba PENDING, que ahora frenaría los cobros siguientes."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)

        _signed_post(_tx_event(payment.wompi_reference, final_status))

        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.DECLINED
        assert tenant.billing_status == "past_due"
        with _wompi_charge_returns("APPROVED") as charge:
            assert tasks.process_expired_trial(str(tenant.id))["skipped"] is True
        charge.assert_not_called()

    def test_pending_webhook_keeps_waiting(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)

        _signed_post(_tx_event(payment.wompi_reference, "PENDING"))
        with _wompi_charge_returns("APPROVED") as charge:
            tasks.process_expired_trial(str(tenant.id))

        charge.assert_not_called()
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING


@pytest.mark.django_db
class TestPendingChargeTimeout:
    """Un PENDING que nunca se resuelve no deja al tenant en el limbo: pasado
    `PENDING_CHARGE_TIMEOUT` se da por fallido, como un error de red."""

    def test_a_stale_pending_is_given_up_without_charging_again(self):
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)
        _age(payment, services.PENDING_CHARGE_TIMEOUT.days + 1)

        with _wompi_charge_returns("APPROVED") as charge:
            result = tasks.process_expired_trial(str(tenant.id))

        charge.assert_not_called()
        assert result["status"] == Payment.Status.ERROR
        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.ERROR
        assert tenant.billing_status == "past_due"
        assert Payment.objects.filter(tenant=tenant).count() == 1

    def test_a_pending_inside_the_timeout_keeps_blocking(self):
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)
        _age(payment, services.PENDING_CHARGE_TIMEOUT.days - 1)

        with _wompi_charge_returns("APPROVED") as charge:
            tasks.process_expired_trial(str(tenant.id))

        charge.assert_not_called()
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    def test_monthly_tenant_is_retried_the_run_after_the_timeout(self):
        tenant = Tenant.objects.create(
            name="Mensual", billing_status="active", active=True, next_billing_date=date.today()
        )
        _card(tenant)
        with _wompi_charge_returns("PENDING"):
            tasks.charge_single_tenant(str(tenant.id))
        _age(Payment.objects.get(tenant=tenant), services.PENDING_CHARGE_TIMEOUT.days + 1)

        with _wompi_charge_returns("APPROVED") as charge:
            tasks.charge_single_tenant(str(tenant.id))  # da el PENDING por fallido
            tasks.charge_single_tenant(str(tenant.id))  # reintento normal del moroso

        assert charge.call_count == 1
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        statuses = sorted(Payment.objects.filter(tenant=tenant).values_list("status", flat=True))
        assert statuses == [Payment.Status.APPROVED, Payment.Status.ERROR]

    def test_late_approval_of_a_given_up_charge_still_counts(self, settings):
        """El dinero se cobró: el webhook aprobado se aplica aunque el pago se
        hubiera dado por fallido por plazo."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)
        _age(payment, services.PENDING_CHARGE_TIMEOUT.days + 1)
        tasks.process_expired_trial(str(tenant.id))

        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        assert tenant.billing_status == "active"

    def test_late_decline_of_an_old_charge_does_not_downgrade_a_newer_payment(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        old = _pending_payment(tenant, reference="TC-OLD")
        Payment.objects.filter(pk=old.pk).update(status=Payment.Status.ERROR)
        _age(old, 5)
        _pending_payment(tenant, reference="TC-NEW")
        _signed_post(_tx_event("TC-NEW", "APPROVED", tx_id="wompi-tx-new"))

        _signed_post(_tx_event("TC-OLD", "DECLINED", tx_id="wompi-tx-old"))

        old.refresh_from_db()
        tenant.refresh_from_db()
        assert old.status == Payment.Status.DECLINED
        assert tenant.billing_status == "active"


def _cancelled_tenant_with_pending_charge():
    """Cancelación ya aplicada con un cobro que quedó PENDING de antes."""
    tenant = Tenant.objects.create(
        name="Cancelado con cobro en curso",
        billing_status="cancelled",
        active=True,
        next_billing_date=None,
        cancellation_requested_at=timezone.now() - timedelta(days=31),
        cancellation_effective_at=date.today() - timedelta(days=1),
    )
    user = User.objects.create_user(
        email=f"admin-{tenant.pk.hex[:6]}@tardio.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    _card(tenant)
    return tenant, user, _pending_payment(tenant, reference=f"TC-LATE-{tenant.pk.hex[:6]}")


@pytest.mark.django_db
class TestLatePaymentAfterTheCancellation:
    """Política: el pago aprobado tarde deja sin efecto la cancelación ya
    aplicada y el período pagado queda vigente. La cancelación no se borra: su
    fecha efectiva pasa al final de ese período, así que la tarea no vuelve a
    cancelar antes de tiempo y el dispatcher no renueva a quien pidió cancelar.
    """

    def test_the_paid_period_survives_the_cancellation_task(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _, payment = _cancelled_tenant_with_pending_charge()

        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))
        applied = tasks.apply_scheduled_cancellations()

        paid_until = timezone.localdate() + timedelta(days=30)
        tenant.refresh_from_db()
        assert applied == {"applied": 0}
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date == paid_until
        assert tenant.cancellation_effective_at == paid_until

    def test_the_customer_who_cancelled_is_not_charged_again(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _, payment = _cancelled_tenant_with_pending_charge()
        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))
        Tenant.objects.filter(pk=tenant.pk).update(next_billing_date=date.today())

        with patch.object(tasks.charge_single_tenant, "delay") as delay:
            assert tasks.charge_monthly_subscriptions() == {"dispatched": 0}
        delay.assert_not_called()

    def test_the_cancellation_applies_when_the_paid_period_ends(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _, payment = _cancelled_tenant_with_pending_charge()
        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))
        Tenant.objects.filter(pk=tenant.pk).update(cancellation_effective_at=date.today())

        assert tasks.apply_scheduled_cancellations() == {"applied": 1}
        tenant.refresh_from_db()
        assert tenant.billing_status == "cancelled"

    def test_the_customer_can_revoke_it_to_stay(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, user, payment = _cancelled_tenant_with_pending_charge()
        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        resp = _auth_client(user).delete("/api/v1/billing/cancel/")

        assert resp.status_code == 200
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.cancellation_effective_at is None
        assert tenant.next_billing_date == timezone.localdate() + timedelta(days=30)

    def test_a_scheduled_cancellation_before_the_period_end_moves_to_it(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        Tenant.objects.filter(pk=tenant.pk).update(
            billing_status="active", cancellation_effective_at=date.today() + timedelta(days=5)
        )
        payment = _pending_payment(tenant)

        _signed_post(_tx_event(payment.wompi_reference, "APPROVED"))

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at == timezone.localdate() + timedelta(days=30)

    def test_a_late_decline_does_not_reopen_a_cancelled_account(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _, payment = _cancelled_tenant_with_pending_charge()

        _signed_post(_tx_event(payment.wompi_reference, "DECLINED"))

        tenant.refresh_from_db()
        assert tenant.billing_status == "cancelled"


def _on_day(offset):
    """Simula la corrida de otro día: "hoy" desplazado `offset` días.

    `billing.tasks` y `billing.services` comparan y fechan con
    `timezone.localdate()`, así que se desplaza esa función. No hay freezegun en
    el proyecto.
    """
    real_localdate = timezone.localdate

    def shifted(value=None, timezone=None):
        if value is not None:
            return real_localdate(value, timezone)
        return real_localdate(timezone=timezone) + timedelta(days=offset)

    return patch("django.utils.timezone.localdate", shifted)


def _run_dispatcher_on(offset):
    """Corre el dispatcher mensual `offset` días después de hoy y devuelve los ids
    que despachó, sin encolar nada."""
    with _on_day(offset), patch.object(tasks.charge_single_tenant, "delay") as delay:
        tasks.charge_monthly_subscriptions()
    return {call.args[0] for call in delay.call_args_list}


def _charge_on(offset, tenant, status="APPROVED"):
    with _on_day(offset), _wompi_charge_returns(status) as charge:
        result = tasks.charge_single_tenant(str(tenant.id))
    return result, charge


@pytest.mark.django_db
class TestExpiredTrialWithScheduledCancellation:
    """Con cancelación programada, el fin de la prueba no cobra.

    Mismo criterio que `charge_monthly_subscriptions`. El tenant se queda en su
    prueba vencida (solo lectura) hasta la fecha efectiva y ahí
    `apply_scheduled_cancellations` lo cancela: no queda en un estado sin salida.
    """

    def _tenant(self, effective_in_days=10):
        tenant = _expired_trial_tenant()
        Tenant.objects.filter(pk=tenant.pk).update(
            cancellation_requested_at=timezone.now() - timedelta(days=20),
            cancellation_effective_at=date.today() + timedelta(days=effective_in_days),
        )
        tenant.refresh_from_db()
        return tenant

    def test_the_card_is_not_charged(self):
        tenant = self._tenant()

        with _wompi_charge_returns("APPROVED") as charge:
            result = tasks.process_expired_trial(str(tenant.id))

        charge.assert_not_called()
        assert result == {"tenant_id": str(tenant.id), "status": "cancellation_scheduled"}
        assert not Payment.objects.filter(tenant=tenant).exists()
        tenant.refresh_from_db()
        assert (tenant.billing_status, tenant.active, tenant.next_billing_date) == (
            "trial",
            True,
            None,
        )

    def test_it_stays_read_only_until_the_effective_date_and_then_is_cancelled(self):
        tenant = self._tenant()
        with _wompi_charge_returns("APPROVED") as charge:
            tasks.process_expired_trial(str(tenant.id))
            tasks.process_expired_trial(str(tenant.id))  # corrida del día siguiente
        assert tasks.apply_scheduled_cancellations() == {"applied": 0}

        Tenant.objects.filter(pk=tenant.pk).update(cancellation_effective_at=date.today())
        assert tasks.apply_scheduled_cancellations() == {"applied": 1}

        charge.assert_not_called()
        tenant.refresh_from_db()
        assert (tenant.billing_status, tenant.active, tenant.next_billing_date) == (
            "cancelled",
            True,
            None,
        )
        with patch.object(tasks.process_expired_trial, "delay") as delay:
            assert tasks.check_expired_trials() == {"dispatched": 0}
        delay.assert_not_called()

    def test_revoking_the_cancellation_charges_it_like_any_trial_end(self):
        tenant = self._tenant()
        with _wompi_charge_returns("APPROVED") as charge:
            tasks.process_expired_trial(str(tenant.id))
            services.revoke_cancellation(tenant)
            result = tasks.process_expired_trial(str(tenant.id))

        charge.assert_called_once()
        assert result["status"] == Payment.Status.APPROVED
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"


@pytest.mark.django_db
class TestFailedTrialChargeIsRetried:
    """Un cobro de fin de prueba fallido entra al ciclo del dispatcher mensual.

    Antes quedaba `past_due` con `next_billing_date` en null: ni el dispatcher
    (filtra por fecha) ni `check_expired_trials` (filtra `trial`) lo volvían a
    tomar, y seguía en solo lectura hasta activar una licencia a mano.
    """

    def test_a_declined_trial_charge_is_retried_by_the_next_dispatcher_run(self):
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("DECLINED"):
            tasks.process_expired_trial(str(tenant.id))
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"
        assert tenant.next_billing_date == date.today() + timedelta(days=1)

        # La corrida de hoy (una hora después del rechazo) no lo reintenta.
        assert _run_dispatcher_on(0) == set()
        assert _run_dispatcher_on(1) == {str(tenant.id)}
        result, charge = _charge_on(1, tenant, "APPROVED")

        charge.assert_called_once()
        assert result["status"] == Payment.Status.APPROVED
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.trial_ends_at is None
        assert tenant.next_billing_date == date.today() + timedelta(days=31)

    def test_a_retry_that_fails_again_keeps_being_retried_daily(self):
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("DECLINED"):
            tasks.process_expired_trial(str(tenant.id))

        _charge_on(1, tenant, "DECLINED")

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"
        assert tenant.next_billing_date == date.today() + timedelta(days=1)
        assert _run_dispatcher_on(2) == {str(tenant.id)}

    def test_a_given_up_pending_trial_charge_is_retried_the_next_day(self):
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        _age(Payment.objects.get(tenant=tenant), services.PENDING_CHARGE_TIMEOUT.days + 1)
        with _wompi_charge_returns("APPROVED") as charge:
            tasks.process_expired_trial(str(tenant.id))  # da el PENDING por fallido
        charge.assert_not_called()

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"
        assert tenant.next_billing_date == date.today() + timedelta(days=1)
        assert _run_dispatcher_on(1) == {str(tenant.id)}

    def test_a_late_webhook_decline_does_not_leave_the_date_empty(self, settings):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)

        _signed_post(_tx_event(payment.wompi_reference, "DECLINED"))

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"
        assert tenant.next_billing_date == date.today() + timedelta(days=1)
        assert _run_dispatcher_on(1) == {str(tenant.id)}

    def test_with_a_scheduled_cancellation_it_is_not_retried(self):
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("DECLINED"):
            tasks.process_expired_trial(str(tenant.id))
        tenant.refresh_from_db()
        services.schedule_cancellation(tenant)

        assert _run_dispatcher_on(1) == set()
        result, charge = _charge_on(1, tenant, "APPROVED")
        charge.assert_not_called()
        assert result["skipped"] is True

    def test_a_licensed_tenant_is_not_put_on_a_billing_cycle_by_a_late_decline(self, settings):
        """Solo el cobro de fin de prueba agenda fecha: a quien tiene licencia no
        se le cobra de forma recurrente."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        payment = _pending_payment(tenant, reference="TC-LICENCIA")
        services.activate_license(tenant, "profesional")

        _signed_post(_tx_event(payment.wompi_reference, "DECLINED"))

        tenant.refresh_from_db()
        assert tenant.next_billing_date is None


def _payment(tenant, reference, status, start_days_ago, tx_id=""):
    start = timezone.localdate() - timedelta(days=start_days_ago)
    payment = Payment.objects.create(
        tenant=tenant,
        amount_in_cents=250_000_000,
        status=status,
        wompi_reference=reference,
        wompi_transaction_id=tx_id,
        period_start=start,
        period_end=start + timedelta(days=30),
    )
    _age(payment, start_days_ago)
    payment.refresh_from_db()
    return payment


def _double_payment_records(caplog):
    return [
        record
        for record in caplog.records
        if record.name == "billing.services"
        and services.DOUBLE_PAYMENT_LOG_MARKER in record.getMessage()
    ]


@pytest.mark.django_db
class TestLateApprovalOfAPaidPeriodIsFlagged:
    """Un cobro dado por fallido que Wompi aprueba tarde, cuando ya se aprobó su
    reintento, es un doble cobro. No hay reembolso ni anulación con Wompi: se
    deja un log de error con marcador fijo para resolverlo a mano y no se toca
    nada más. "Mismo período": los rangos `[period_start, period_end)` de los
    dos pagos aprobados se solapan.
    """

    @pytest.mark.parametrize("given_up_as", [Payment.Status.ERROR, Payment.Status.DECLINED])
    def test_the_late_approval_is_logged_with_both_payments(self, settings, caplog, given_up_as):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        old = _payment(tenant, "TC-VIEJO", given_up_as, start_days_ago=5)
        retry = _payment(tenant, "TC-REINTENTO", Payment.Status.APPROVED, 1, tx_id="wompi-tx-r")
        paid_until = timezone.localdate() - timedelta(days=1) + timedelta(days=30)
        Tenant.objects.filter(pk=tenant.pk).update(
            billing_status="active", next_billing_date=paid_until
        )

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            resp = _signed_post(_tx_event("TC-VIEJO", "APPROVED", tx_id="wompi-tx-viejo"))

        assert resp.status_code == 200
        [record] = _double_payment_records(caplog)
        assert record.levelno == logging.ERROR
        message = record.getMessage()
        for expected in (
            f"tenant={tenant.pk}",
            f"payment={old.pk}",
            "reference=TC-VIEJO",
            "wompi_tx=wompi-tx-viejo",
            f"other_payment={retry.pk}",
            "other_reference=TC-REINTENTO",
            "other_wompi_tx=wompi-tx-r",
            "amount_in_cents=250000000",
            f"period={old.period_start}/{old.period_end}",
            f"other_period={retry.period_start}/{retry.period_end}",
        ):
            assert expected in message
        assert record.billing_double_payment["payment_ids"] == [str(old.pk), str(retry.pk)]

    def test_it_changes_nothing_beyond_recording_the_late_approval(self, settings, caplog):
        """Lo mismo que ya hacía el webhook con un aprobado tardío: el pago queda
        aprobado y corre `start_paid_period`. El reintento no se toca y no se
        crea ni anula ningún pago."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        _payment(tenant, "TC-VIEJO", Payment.Status.ERROR, start_days_ago=5)
        retry = _payment(tenant, "TC-REINTENTO", Payment.Status.APPROVED, 1, tx_id="wompi-tx-r")
        Tenant.objects.filter(pk=tenant.pk).update(
            billing_status="active",
            next_billing_date=retry.period_end,
            cancellation_effective_at=None,
        )

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _signed_post(_tx_event("TC-VIEJO", "APPROVED", tx_id="wompi-tx-viejo"))

        assert len(_double_payment_records(caplog)) == 1
        old = Payment.objects.get(wompi_reference="TC-VIEJO")
        assert (old.status, old.wompi_transaction_id) == (Payment.Status.APPROVED, "wompi-tx-viejo")
        untouched = Payment.objects.get(pk=retry.pk)
        assert (untouched.status, untouched.updated_at) == (retry.status, retry.updated_at)
        assert Payment.objects.filter(tenant=tenant).count() == 2
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date == timezone.localdate() + timedelta(days=30)
        assert tenant.cancellation_effective_at is None
        assert tenant.active is True

    def test_consecutive_monthly_payments_are_not_flagged(self, settings, caplog):
        """El cobro siguiente empieza el día en que termina el anterior: solo se
        tocan en el borde, no es el mismo período."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        _payment(tenant, "TC-MES-1", Payment.Status.APPROVED, start_days_ago=30)
        _payment(tenant, "TC-MES-2", Payment.Status.PENDING, start_days_ago=0)

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _signed_post(_tx_event("TC-MES-2", "APPROVED"))

        assert _double_payment_records(caplog) == []
        assert Payment.objects.get(wompi_reference="TC-MES-2").status == Payment.Status.APPROVED

    def test_a_repeated_approved_webhook_is_flagged_once(self, settings, caplog):
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant, _ = _make_tenant_admin()
        _payment(tenant, "TC-VIEJO", Payment.Status.ERROR, start_days_ago=5)
        _payment(tenant, "TC-REINTENTO", Payment.Status.APPROVED, 1)

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _signed_post(_tx_event("TC-VIEJO", "APPROVED"))
            _signed_post(_tx_event("TC-VIEJO", "APPROVED"))

        assert len(_double_payment_records(caplog)) == 1

    def test_the_full_flow_given_up_retried_and_approved_late(self, settings, caplog):
        """El caso real de punta a punta: PENDING de fin de prueba vencido, el
        reintento del dispatcher se aprueba y después llega el aprobado del
        primero."""
        settings.WOMPI_EVENTS_SECRET = WOMPI_TEST_SECRET
        tenant = _expired_trial_tenant()
        with _wompi_charge_returns("PENDING"):
            tasks.process_expired_trial(str(tenant.id))
        first = Payment.objects.get(tenant=tenant)
        _age(first, services.PENDING_CHARGE_TIMEOUT.days + 1)
        tasks.process_expired_trial(str(tenant.id))
        _charge_on(1, tenant, "APPROVED")
        retry = Payment.objects.exclude(pk=first.pk).get(tenant=tenant)
        assert retry.status == Payment.Status.APPROVED

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _signed_post(_tx_event(first.wompi_reference, "APPROVED"))

        [record] = _double_payment_records(caplog)
        assert f"payment={first.pk}" in record.getMessage()
        assert f"other_payment={retry.pk}" in record.getMessage()
