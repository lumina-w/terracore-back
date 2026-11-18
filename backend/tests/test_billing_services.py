"""Tests de la capa de servicio de billing (billing/services.py).

Separado de test_billing.py (superficie HTTP) y test_billing_tasks.py (tareas
Celery) porque esos dos mockean `process_charge` entero, que es justamente la
función que aquí se ejercita de verdad. Lo único que se mockea es la llamada de
red a Wompi.
"""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from billing import services
from billing.models import Payment, PaymentMethod
from core.models import Tenant

pytestmark = pytest.mark.django_db

SEMILLA_CENTS = 250_000_000


def _tenant(**overrides):
    defaults = {
        "name": "ChargeTest",
        "plan": "semilla",
        "billing_status": "trial",
        "active": True,
    }
    defaults.update(overrides)
    return Tenant.objects.create(**defaults)


def _payment_method(tenant):
    return PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token="tok_test",
        wompi_payment_source_id=3891,
        last_four="4242",
        card_brand="VISA",
    )


def _wompi_returns(status, tx_id="wompi-tx-1"):
    return patch.object(
        services.wompi_service,
        "charge_payment_source",
        return_value={"id": tx_id, "status": status},
    )


class TestProcessChargeApproved:
    def test_creates_approved_payment(self):
        tenant = _tenant()
        _payment_method(tenant)

        with _wompi_returns("APPROVED") as charge:
            payment = services.process_charge(tenant)

        charge.assert_called_once()
        assert payment.status == Payment.Status.APPROVED
        assert payment.wompi_transaction_id == "wompi-tx-1"
        assert payment.amount_in_cents == SEMILLA_CENTS
        assert payment.wompi_reference.startswith(f"TC-{tenant.id}-")

        payment.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED

    def test_activates_tenant_and_advances_billing_date_30_days(self):
        tenant = _tenant(billing_status="trial")
        _payment_method(tenant)
        today = date.today()

        with _wompi_returns("APPROVED"):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date == today + timedelta(days=30)

    def test_clears_trial_end_on_approval(self):
        tenant = _tenant(billing_status="trial")
        tenant.trial_ends_at = timezone.now() + timedelta(days=3)
        tenant.save(update_fields=["trial_ends_at"])
        _payment_method(tenant)

        with _wompi_returns("APPROVED"):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.trial_ends_at is None

    def test_payment_period_covers_30_days(self):
        tenant = _tenant()
        _payment_method(tenant)
        today = date.today()

        with _wompi_returns("APPROVED"):
            payment = services.process_charge(tenant)

        assert payment.period_start == today
        assert payment.period_end == today + timedelta(days=30)


class TestProcessChargeDeclined:
    def test_marks_payment_declined_and_tenant_past_due(self):
        tenant = _tenant(billing_status="active")
        _payment_method(tenant)

        with _wompi_returns("DECLINED", tx_id="wompi-tx-2"):
            payment = services.process_charge(tenant)

        assert payment.status == Payment.Status.DECLINED
        assert payment.wompi_transaction_id == "wompi-tx-2"

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_does_not_advance_billing_date_on_decline(self):
        tenant = _tenant(billing_status="active")
        _payment_method(tenant)

        with _wompi_returns("DECLINED"):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.next_billing_date is None

    def test_declined_and_voided_and_error_mark_past_due(self):
        for status in ("DECLINED", "VOIDED", "ERROR"):
            tenant = _tenant(billing_status="active")
            _payment_method(tenant)

            with _wompi_returns(status):
                payment = services.process_charge(tenant)

            assert payment.status == Payment.Status.DECLINED, status
            tenant.refresh_from_db()
            assert tenant.billing_status == "past_due", status

    def test_pending_is_not_terminal_and_changes_nothing(self):
        """PENDING (cobro en curso, típico de PSE) deja el pago en PENDING y no
        toca al tenant: el webhook traerá el estado final. Coincide con
        WompiWebhookView. Antes marcaba past_due, dejando moroso a quien tenía un
        cobro en proceso."""
        tenant = _tenant(billing_status="active")
        _payment_method(tenant)

        with _wompi_returns("PENDING"):
            payment = services.process_charge(tenant)

        assert payment.status == Payment.Status.PENDING
        assert payment.wompi_transaction_id == "wompi-tx-1"
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"


class TestProcessChargeWompiError:
    def test_network_error_marks_payment_error_and_tenant_past_due(self):
        tenant = _tenant(billing_status="active")
        _payment_method(tenant)

        with patch.object(
            services.wompi_service,
            "charge_payment_source",
            side_effect=RuntimeError("Wompi connection error"),
        ):
            payment = services.process_charge(tenant)

        assert payment.status == Payment.Status.ERROR
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"


class TestProcessChargeWithoutPaymentMethod:
    """El tenant sin método de pago queda moroso, no con servicio gratis.

    Antes se lanzaba ValueError sin tocar nada, `charge_single_tenant` se comía
    la excepción y, como `next_billing_date` no avanzaba, el dispatcher dejaba
    de encontrar al tenant al día siguiente. Un cliente que borraba su tarjeta
    conservaba el plan activo indefinidamente y gratis.
    """

    def test_raises_value_error(self):
        tenant = _tenant(billing_status="active")
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

        with pytest.raises(ValueError, match="no tiene método de pago"):
            services.process_charge(tenant)

    def test_marks_tenant_past_due(self):
        tenant = _tenant(billing_status="active")

        with pytest.raises(ValueError):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_no_payment_row_is_created(self):
        """No hubo intento de cobro, así que no debe quedar un Payment huérfano."""
        tenant = _tenant(billing_status="active")

        with pytest.raises(ValueError):
            services.process_charge(tenant)

        assert Payment.objects.filter(tenant=tenant).count() == 0

    def test_is_idempotent_when_already_past_due(self):
        tenant = _tenant(billing_status="past_due")

        with pytest.raises(ValueError):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"


class TestScheduleCancellation:
    def test_keeps_service_running_for_30_days(self):
        tenant = _tenant(billing_status="active")

        services.schedule_cancellation(tenant)

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at == date.today() + timedelta(days=30)
        assert tenant.cancellation_requested_at is not None
        # Sigue activo: la cancelación es futura, no inmediata.
        assert tenant.billing_status == "active"

    def test_is_idempotent_and_does_not_extend_the_window(self):
        """Repetir la petición no debe correr la fecha hacia adelante."""
        tenant = _tenant(billing_status="active")

        services.schedule_cancellation(tenant)
        first_date = tenant.cancellation_effective_at

        services.schedule_cancellation(tenant)
        tenant.refresh_from_db()

        assert tenant.cancellation_effective_at == first_date

    def test_revoke_clears_the_schedule(self):
        tenant = _tenant(billing_status="active")
        services.schedule_cancellation(tenant)

        services.revoke_cancellation(tenant)

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at is None
        assert tenant.cancellation_requested_at is None
        assert tenant.has_scheduled_cancellation is False


class TestApplyCancellation:
    def test_leaves_tenant_readable_but_not_billable(self):
        """Cancelado es solo lectura, no bloqueo total: los datos se conservan
        y el cliente todavía puede consultarlos y exportarlos."""
        tenant = _tenant(billing_status="active", next_billing_date=date.today())

        services.apply_cancellation(tenant)

        tenant.refresh_from_db()
        assert tenant.billing_status == "cancelled"
        assert tenant.next_billing_date is None
        # active=True a propósito: TenantMiddleware seguiría resolviendo el
        # tenant, y TrialExpiredMiddleware bloquea solo las escrituras.
        assert tenant.active is True


class TestProcessChargeDailyIdempotency:
    """Una cola con copias de `charge_single_tenant` no cobra la tarjeta varias
    veces el mismo día: un rechazo deja `next_billing_date` vencida y cada copia
    seguía siendo elegible."""

    def _due(self):
        tenant = _tenant(
            billing_status="past_due", next_billing_date=timezone.localdate() - timedelta(days=1)
        )
        _payment_method(tenant)
        return tenant

    def test_three_copies_with_a_declined_card_charge_once(self):
        tenant = self._due()

        with _wompi_returns("DECLINED") as charge:
            first = services.process_charge(tenant)
            second = services.process_charge(tenant)
            third = services.process_charge(tenant)

        assert charge.call_count == 1
        assert first.pk == second.pk == third.pk
        assert Payment.objects.filter(tenant=tenant).count() == 1

    def test_three_copies_with_a_wompi_error_charge_once(self):
        tenant = self._due()

        with patch.object(
            services.wompi_service, "charge_payment_source", side_effect=RuntimeError("boom")
        ) as charge:
            for _ in range(3):
                services.process_charge(tenant)

        assert charge.call_count == 1
        assert Payment.objects.filter(tenant=tenant, status=Payment.Status.ERROR).count() == 1

    def test_retries_on_the_next_day(self):
        tenant = self._due()

        with _wompi_returns("DECLINED"):
            services.process_charge(tenant)
        # El intento de ayer no bloquea el de hoy.
        Payment.objects.filter(tenant=tenant).update(created_at=timezone.now() - timedelta(days=1))

        with _wompi_returns("APPROVED") as charge:
            payment = services.process_charge(tenant)

        charge.assert_called_once()
        assert payment.status == Payment.Status.APPROVED

    def test_charge_single_tenant_copies_do_not_recharge(self):
        from billing import tasks

        tenant = self._due()

        with _wompi_returns("DECLINED") as charge:
            results = [tasks.charge_single_tenant(str(tenant.id)) for _ in range(3)]

        assert charge.call_count == 1
        assert {r["status"] for r in results} == {Payment.Status.DECLINED}
