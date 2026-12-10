"""Consulta periódica de los cobros PENDING (`billing.tasks.poll_pending_payments`).

Wompi crea toda transacción en PENDING y avisa el resultado con el evento
`transaction.updated`; su documentación pide además consultar la transacción
(`GET /v1/transactions/{id}`, con la llave privada). Aquí la consulta es además
la red de seguridad del webhook, porque la ventana anti-replay rechaza los
reintentos de Wompi (ver test_wompi_signature.py).

Los dos caminos aplican el resultado por `services.apply_wompi_transaction`:
estos tests fijan que es idempotente, para que webhook y consulta puedan
coincidir en cualquier orden sin efecto doble.

Ningún test habla con Wompi: la red va mockeada.
"""

import hashlib
import json
import logging
import time
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.conf import settings as django_settings
from django.utils import timezone
from rest_framework.test import APIClient

from billing import services, tasks
from billing.models import Payment, PaymentMethod
from core.models import Tenant

pytestmark = pytest.mark.django_db

WEBHOOK_URL = "/api/v1/billing/webhook/"
EVENTS_SECRET = "test_events_secret"
BASE_URL = "https://sandbox.wompi.co/v1"


@pytest.fixture(autouse=True)
def _wompi_settings(settings):
    # De relleno y armada por partes: un literal entero con forma de llave dispara
    # el escáner de secretos (gitleaks).
    settings.WOMPI_PRIVATE_KEY = "_".join(["prv", "test", "PrivadaDeMentira123"])
    settings.WOMPI_EVENTS_SECRET = EVENTS_SECRET
    settings.WOMPI_BASE_URL = BASE_URL


class _Resp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = {} if body is None else body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)


def _wompi_get(responses):
    """Mockea `GET /transactions/{id}`. `responses` es id -> (status HTTP, data)
    o una excepción que la petición lanza."""

    def _get(url, **kwargs):
        tx_id = url.rsplit("/", 1)[-1]
        answer = responses[tx_id]
        if isinstance(answer, Exception):
            raise answer
        status_code, data = answer
        return _Resp(status_code, {"data": data} if status_code < 400 else data)

    return patch("billing.wompi_service.requests.get", MagicMock(side_effect=_get))


def _tx(payment, status, **extra):
    """La transacción tal como la devuelve Wompi para ese pago."""
    return (
        200,
        {
            "id": payment.wompi_transaction_id,
            "reference": payment.wompi_reference,
            "status": status,
            "amount_in_cents": payment.amount_in_cents,
            "currency": "COP",
            "payment_method_type": "CARD",
            **extra,
        },
    )


def _tenant(name="Consulta", **kwargs):
    defaults = {"plan": "semilla", "billing_status": "trial", "active": True}
    defaults.update(kwargs)
    tenant = Tenant.objects.create(name=name, **defaults)
    PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token="tok_test",
        wompi_payment_source_id=3891,
        last_four="4242",
        card_brand="VISA",
    )
    return tenant


def _payment(tenant, reference, tx_id="tx-1", status=Payment.Status.PENDING):
    today = timezone.localdate()
    return Payment.objects.create(
        tenant=tenant,
        amount_in_cents=250_000_000,
        status=status,
        wompi_reference=reference,
        wompi_transaction_id=tx_id,
        period_start=today,
        period_end=today + timedelta(days=30),
    )


def _webhook(payment, status):
    """Evento `transaction.updated` firmado, con la forma documentada, por la
    vista real."""
    timestamp = int(time.time())
    tx_id = payment.wompi_transaction_id
    checksum = hashlib.sha256(f"{tx_id}{status}{timestamp}{EVENTS_SECRET}".encode()).hexdigest()
    event = {
        "event": "transaction.updated",
        "data": {
            "transaction": {
                "id": tx_id,
                "reference": payment.wompi_reference,
                "status": status,
            }
        },
        "signature": {
            "properties": ["transaction.id", "transaction.status"],
            "checksum": checksum,
        },
        "timestamp": timestamp,
    }
    resp = APIClient().post(
        WEBHOOK_URL,
        data=json.dumps(event),
        content_type="application/json",
        HTTP_X_EVENT_CHECKSUM=checksum,
    )
    assert resp.status_code == 200, resp.data
    return resp


def _on_day(offset):
    """Simula otro día: "hoy" desplazado `offset` días (no hay freezegun)."""
    real_localdate = timezone.localdate

    def shifted(value=None, timezone=None):
        if value is not None:
            return real_localdate(value, timezone)
        return real_localdate(timezone=timezone) + timedelta(days=offset)

    return patch("django.utils.timezone.localdate", shifted)


def _double_payment_records(caplog):
    return [
        record
        for record in caplog.records
        if services.DOUBLE_PAYMENT_LOG_MARKER in record.getMessage()
    ]


class TestEachFinalStatus:
    def test_approved_starts_the_paid_period(self):
        tenant = _tenant(trial_ends_at=timezone.now() - timedelta(days=1))
        payment = _payment(tenant, "TC-APROBADO")

        with _wompi_get({"tx-1": _tx(payment, "APPROVED")}) as get:
            result = tasks.poll_pending_payments()

        get.assert_called_once()
        assert get.call_args.args == (f"{BASE_URL}/transactions/tx-1",)
        assert result == {"checked": 1, "resolved": 1, "still_pending": 0, "failed": 0}
        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        assert payment.wompi_transaction_id == "tx-1"
        assert tenant.billing_status == "active"
        assert tenant.trial_ends_at is None
        assert tenant.next_billing_date == timezone.localdate() + timedelta(days=30)

    def test_a_transaction_for_another_amount_is_not_applied(self):
        tenant = _tenant(trial_ends_at=timezone.now() - timedelta(days=1))
        payment = _payment(tenant, "TC-OTRO-MONTO")

        with _wompi_get({"tx-1": _tx(payment, "APPROVED", amount_in_cents=1)}):
            result = tasks.poll_pending_payments()

        assert result == {"checked": 1, "resolved": 0, "still_pending": 0, "failed": 1}
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING

    @pytest.mark.parametrize("final_status", ["DECLINED", "VOIDED", "ERROR"])
    def test_a_failed_status_declines_the_payment_and_marks_past_due(self, final_status):
        tenant = _tenant(billing_status="active", next_billing_date=timezone.localdate())
        payment = _payment(tenant, "TC-FALLIDO")

        with _wompi_get(
            {"tx-1": _tx(payment, final_status, status_message="Fondos Insuficientes")}
        ):
            result = tasks.poll_pending_payments()

        assert result == {"checked": 1, "resolved": 1, "still_pending": 0, "failed": 0}
        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.DECLINED
        assert tenant.billing_status == "past_due"
        # Sigue vencido: el dispatcher lo reintenta mañana, como con el webhook.
        assert tenant.next_billing_date == timezone.localdate()

    def test_pending_changes_nothing_and_is_asked_again_next_run(self):
        tenant = _tenant(billing_status="active")
        payment = _payment(tenant, "TC-PENDIENTE")

        with _wompi_get({"tx-1": _tx(payment, "PENDING")}) as get:
            first = tasks.poll_pending_payments()
            second = tasks.poll_pending_payments()

        assert get.call_count == 2
        assert first == second == {"checked": 1, "resolved": 0, "still_pending": 1, "failed": 0}
        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.PENDING
        assert tenant.billing_status == "active"

    def test_an_unknown_status_is_not_final(self):
        tenant = _tenant(billing_status="active")
        payment = _payment(tenant, "TC-RARO")

        with _wompi_get({"tx-1": _tx(payment, "ALGO_NUEVO")}):
            result = tasks.poll_pending_payments()

        assert result["still_pending"] == 1
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING


class TestWhatIsAsked:
    def test_only_pending_payments_with_a_transaction_id(self):
        tenant = _tenant(billing_status="active")
        asked = _payment(tenant, "TC-CON-ID", tx_id="tx-con-id")
        _payment(tenant, "TC-SIN-ID", tx_id=None)
        _payment(tenant, "TC-ID-VACIO", tx_id="")
        _payment(tenant, "TC-YA-APROBADO", tx_id="tx-aprobado", status=Payment.Status.APPROVED)
        _payment(tenant, "TC-YA-DECLINADO", tx_id="tx-declinado", status=Payment.Status.DECLINED)
        _payment(tenant, "TC-EN-ERROR", tx_id="tx-error", status=Payment.Status.ERROR)

        with _wompi_get({"tx-con-id": _tx(asked, "PENDING")}) as get:
            result = tasks.poll_pending_payments()

        assert [call.args[0] for call in get.call_args_list] == [
            f"{BASE_URL}/transactions/tx-con-id"
        ]
        assert result["checked"] == 1

    def test_nothing_pending_means_no_call_to_wompi(self):
        tenant = _tenant(billing_status="active")
        _payment(tenant, "TC-YA", status=Payment.Status.APPROVED)

        with _wompi_get({}) as get:
            result = tasks.poll_pending_payments()

        get.assert_not_called()
        assert result == {"checked": 0, "resolved": 0, "still_pending": 0, "failed": 0}

    def test_a_pending_charge_of_process_charge_is_picked_up(self):
        """De punta a punta: el cobro queda PENDING con su id y la consulta lo cierra."""
        tenant = _tenant(trial_ends_at=timezone.now() - timedelta(days=1))
        with patch.object(
            services.wompi_service,
            "charge_payment_source",
            return_value={"id": "tx-cobro", "status": "PENDING"},
        ):
            tasks.process_expired_trial(str(tenant.id))
        payment = Payment.objects.get(tenant=tenant)
        assert payment.status == Payment.Status.PENDING

        with _wompi_get({"tx-cobro": _tx(payment, "APPROVED")}):
            tasks.poll_pending_payments()

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        # Y la tarea de fin de prueba ya no vuelve a cobrarlo.
        with patch.object(services.wompi_service, "charge_payment_source") as charge:
            assert tasks.process_expired_trial(str(tenant.id))["skipped"] is True
        charge.assert_not_called()

    def test_a_transaction_with_another_reference_is_not_applied(self, caplog):
        tenant = _tenant(billing_status="active")
        payment = _payment(tenant, "TC-MIA")
        other = (200, {"id": "tx-1", "reference": "TC-DE-OTRO", "status": "APPROVED"})

        with caplog.at_level(logging.ERROR, logger="billing.services"), _wompi_get({"tx-1": other}):
            result = tasks.poll_pending_payments()

        assert result == {"checked": 1, "resolved": 0, "still_pending": 0, "failed": 1}
        payment.refresh_from_db()
        assert payment.status == Payment.Status.PENDING
        assert "TC-DE-OTRO" in caplog.text


class TestIdempotentWithTheWebhook:
    def test_poll_then_webhook_changes_nothing_the_second_time(self, caplog):
        tenant = _tenant(trial_ends_at=timezone.now() - timedelta(days=1))
        payment = _payment(tenant, "TC-AMBOS")
        with _wompi_get({"tx-1": _tx(payment, "APPROVED")}):
            tasks.poll_pending_payments()
        tenant.refresh_from_db()
        paid_until = tenant.next_billing_date

        # El evento llega después, incluso otro día: no vuelve a abrir el período.
        with _on_day(3), caplog.at_level(logging.ERROR, logger="billing.services"):
            _webhook(payment, "APPROVED")

        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        assert tenant.next_billing_date == paid_until
        assert _double_payment_records(caplog) == []

    def test_webhook_then_poll_does_not_even_ask(self):
        tenant = _tenant(trial_ends_at=timezone.now() - timedelta(days=1))
        payment = _payment(tenant, "TC-AMBOS-2")
        _webhook(payment, "APPROVED")
        tenant.refresh_from_db()
        paid_until = tenant.next_billing_date

        with _wompi_get({"tx-1": _tx(payment, "APPROVED")}) as get:
            result = tasks.poll_pending_payments()

        get.assert_not_called()
        assert result["checked"] == 0
        tenant.refresh_from_db()
        assert tenant.next_billing_date == paid_until

    def test_poll_declined_then_the_same_webhook_does_not_downgrade_again(self):
        tenant = _tenant(billing_status="active", next_billing_date=timezone.localdate())
        payment = _payment(tenant, "TC-RECHAZO")
        with _wompi_get({"tx-1": _tx(payment, "DECLINED")}):
            tasks.poll_pending_payments()
        # El cliente se puso al día por otro camino antes de que llegue el evento.
        Tenant.objects.filter(pk=tenant.pk).update(billing_status="active")

        _webhook(payment, "DECLINED")

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"


class TestApplyingTheSameFinalStatusTwiceIsANoOp:
    """Antes no lo era: estos tres casos fallaban con el `apply_wompi_transaction`
    anterior, que no miraba el estado que el pago ya tenía."""

    def _reloaded(self, payment):
        return Payment.objects.select_related("tenant").get(pk=payment.pk)

    def test_a_second_approved_on_a_later_day_does_not_move_the_billing_date(self):
        tenant = _tenant()
        payment = _payment(tenant, "TC-DOS-VECES")
        services.apply_wompi_transaction(payment, "APPROVED", "tx-1")
        tenant.refresh_from_db()
        paid_until = tenant.next_billing_date

        with _on_day(3):
            services.apply_wompi_transaction(self._reloaded(payment), "APPROVED", "tx-1")

        tenant.refresh_from_db()
        assert tenant.next_billing_date == paid_until

    def test_a_second_approved_does_not_reactivate_a_tenant_that_fell_behind_later(self):
        tenant = _tenant()
        payment = _payment(tenant, "TC-DOS-VECES-2")
        services.apply_wompi_transaction(payment, "APPROVED", "tx-1")
        Tenant.objects.filter(pk=tenant.pk).update(billing_status="past_due")

        services.apply_wompi_transaction(self._reloaded(payment), "APPROVED", "tx-1")

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    @pytest.mark.parametrize("repeat", ["DECLINED", "VOIDED", "ERROR"])
    def test_a_second_failure_does_not_downgrade_a_tenant_that_recovered(self, repeat):
        tenant = _tenant(billing_status="active")
        payment = _payment(tenant, "TC-DOS-VECES-3")
        services.apply_wompi_transaction(payment, "DECLINED", "tx-1")
        Tenant.objects.filter(pk=tenant.pk).update(billing_status="active")

        services.apply_wompi_transaction(self._reloaded(payment), repeat, "tx-1")

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"

    def test_the_double_payment_is_flagged_once(self, caplog):
        tenant = _tenant(billing_status="active")
        payment = _payment(tenant, "TC-TARDIO")
        _payment(tenant, "TC-REINTENTO", tx_id="tx-2", status=Payment.Status.APPROVED)

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            services.apply_wompi_transaction(payment, "APPROVED", "tx-1")
            services.apply_wompi_transaction(self._reloaded(payment), "APPROVED", "tx-1")

        assert len(_double_payment_records(caplog)) == 1

    def test_the_callers_instance_is_left_up_to_date(self):
        tenant = _tenant()
        payment = _payment(tenant, "TC-INSTANCIA", tx_id="tx-viejo")

        services.apply_wompi_transaction(payment, "APPROVED", "tx-nuevo")

        assert payment.status == Payment.Status.APPROVED
        assert payment.wompi_transaction_id == "tx-nuevo"

    def test_a_real_change_of_status_still_applies(self):
        """No es lo mismo dos veces: un cobro dado por fallido que Wompi aprueba
        tarde sigue contando (el dinero se cobró)."""
        tenant = _tenant(billing_status="past_due")
        payment = _payment(tenant, "TC-CAMBIO", status=Payment.Status.ERROR)

        services.apply_wompi_transaction(payment, "APPROVED", "tx-1")

        tenant.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        assert tenant.billing_status == "active"


class TestWhenWompiDoesNotAnswer:
    def test_one_failure_does_not_stop_the_others(self):
        tenant = _tenant(billing_status="active")
        broken = _payment(tenant, "TC-ROTO", tx_id="tx-roto")
        fine = _payment(_tenant(name="Otro", billing_status="active"), "TC-BIEN", tx_id="tx-bien")
        Payment.objects.filter(pk=broken.pk).update(created_at=timezone.now() - timedelta(hours=1))

        with _wompi_get(
            {"tx-roto": requests.Timeout("sin respuesta"), "tx-bien": _tx(fine, "APPROVED")}
        ) as get:
            result = tasks.poll_pending_payments()

        assert get.call_count == 2
        assert result == {"checked": 2, "resolved": 1, "still_pending": 0, "failed": 1}
        broken.refresh_from_db()
        fine.refresh_from_db()
        assert broken.status == Payment.Status.PENDING
        assert fine.status == Payment.Status.APPROVED

    def test_a_404_leaves_the_payment_pending(self):
        tenant = _tenant(billing_status="active")
        payment = _payment(tenant, "TC-404")
        not_found = (404, {"error": {"type": "NOT_FOUND_ERROR", "reason": "No existe"}})

        with _wompi_get({"tx-1": not_found}):
            result = tasks.poll_pending_payments()

        assert result["failed"] == 1
        payment.refresh_from_db()
        tenant.refresh_from_db()
        assert payment.status == Payment.Status.PENDING
        assert tenant.billing_status == "active"

    def test_transactions_wompi_does_not_know_do_not_stop_the_run(self):
        """Un 404 es de esa transacción: Wompi sí respondió, se sigue con las demás."""
        tenant = _tenant(billing_status="active")
        not_found = (404, {"error": {"type": "NOT_FOUND_ERROR", "reason": "No existe"}})
        responses = {}
        for index in range(4):
            old = _payment(tenant, f"TC-PERDIDO-{index}", tx_id=f"tx-perdido-{index}")
            Payment.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=2))
            responses[f"tx-perdido-{index}"] = not_found
        fine = _payment(_tenant(name="Otro", billing_status="active"), "TC-BIEN", tx_id="tx-bien")
        responses["tx-bien"] = _tx(fine, "APPROVED")

        with _wompi_get(responses) as get:
            result = tasks.poll_pending_payments()

        assert get.call_count == 5
        assert result == {"checked": 5, "resolved": 1, "still_pending": 0, "failed": 4}
        fine.refresh_from_db()
        assert fine.status == Payment.Status.APPROVED

    def test_the_run_gives_up_after_three_failures_in_a_row(self):
        """Wompi caído: no se espera el timeout de cada pago pendiente."""
        tenant = _tenant(billing_status="active")
        responses = {}
        for index in range(6):
            _payment(tenant, f"TC-CAIDO-{index}", tx_id=f"tx-{index}")
            responses[f"tx-{index}"] = requests.ConnectionError("sin red")

        with _wompi_get(responses) as get:
            result = tasks.poll_pending_payments()

        assert get.call_count == services.PENDING_POLL_MAX_CONSECUTIVE_FAILURES == 3
        assert result == {"checked": 3, "resolved": 0, "still_pending": 0, "failed": 3}
        assert Payment.objects.filter(status=Payment.Status.PENDING).count() == 6

    def test_without_the_private_key_nothing_is_asked_and_nothing_changes(self, settings):
        settings.WOMPI_PRIVATE_KEY = ""
        tenant = _tenant(billing_status="active")
        first = _payment(tenant, "TC-SIN-LLAVE-1", tx_id="tx-a")
        _payment(tenant, "TC-SIN-LLAVE-2", tx_id="tx-b")

        with _wompi_get({"tx-a": _tx(first, "APPROVED")}) as get:
            result = tasks.poll_pending_payments()

        get.assert_not_called()
        # Se detiene en el primero: sin llave ninguno va a responder.
        assert result == {"checked": 1, "resolved": 0, "still_pending": 0, "failed": 1}
        assert Payment.objects.filter(status=Payment.Status.PENDING).count() == 2
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"

    def test_a_rejected_private_key_stops_the_run(self):
        tenant = _tenant(billing_status="active")
        _payment(tenant, "TC-401-1", tx_id="tx-a")
        _payment(tenant, "TC-401-2", tx_id="tx-b")
        rejected = (401, {"error": {"type": "INVALID_ACCESS_TOKEN", "reason": "Llave inválida"}})

        with _wompi_get({"tx-a": rejected, "tx-b": rejected}) as get:
            result = tasks.poll_pending_payments()

        assert get.call_count == 1
        assert result["failed"] == 1
        assert Payment.objects.filter(status=Payment.Status.PENDING).count() == 2


class TestSchedule:
    def test_the_poll_is_scheduled_every_ten_minutes(self):
        entry = django_settings.CELERY_BEAT_SCHEDULE["poll-pending-payments"]

        assert entry["task"] == "billing.tasks.poll_pending_payments"
        assert entry["schedule"].minute == set(range(0, 60, 10))
        assert entry["schedule"].hour == set(range(24))

    def test_a_copy_expires_before_the_next_run(self):
        """A lo sumo una copia viva, como el resto de las tareas de beat."""
        entry = django_settings.CELERY_BEAT_SCHEDULE["poll-pending-payments"]

        assert 0 < entry["options"]["expire_seconds"] <= 10 * 60

    def test_the_task_is_registered_under_that_name(self):
        assert tasks.poll_pending_payments.name == "billing.tasks.poll_pending_payments"
