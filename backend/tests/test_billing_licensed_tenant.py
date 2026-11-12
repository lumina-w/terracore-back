"""Un tenant con licencia activa no depende de la tarjeta ni de cobros viejos.

Dos agujeros que dejó la ronda 4, los dos con el mismo origen: un tenant en
prueba con tarjeta que activa una licencia.

- Borrar la tarjeta que le quedó de la prueba lo pasaba a `past_due` (solo
  lectura) aunque la licencia lo cubre.
- El resultado tardío de un cobro que quedó PENDING antes de activar la
  licencia lo degradaba (rechazo) o le abría un ciclo de cobro mensual
  (aprobado: `next_billing_date` a 30 días y el dispatcher cobrándole cada mes).

Sin licencia, los dos caminos siguen igual que antes.
"""

import logging
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing import services, tasks
from billing.models import LicenseCode, Payment, PaymentMethod
from core.models import Tenant

pytestmark = pytest.mark.django_db

ACTIVATE_URL = "/api/v1/billing/activate/"
PAYMENT_METHOD_URL = "/api/v1/billing/payment-method/"
SYNC_URL = "/api/v1/sync/"
WEBHOOK_URL = "/api/v1/billing/webhook/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _admin(**tenant_kwargs):
    tenant = Tenant.objects.create(name="Licencia", plan="semilla", **tenant_kwargs)
    user = User.objects.create_user(
        email=f"admin-{tenant.pk.hex[:6]}@licencia.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _card(tenant):
    return PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token="tok_test",
        wompi_payment_source_id=3891,
        last_four="4242",
        card_brand="VISA",
    )


def _activate(user, code):
    LicenseCode.objects.create(code=code, plan="profesional")
    resp = _client(user).post(ACTIVATE_URL, {"license_code": code}, format="json")
    assert resp.status_code == 200, resp.data
    return LicenseCode.objects.get(code=code)


def _webhook(reference, status, tx_id="wompi-tx-tardio"):
    """Webhook de Wompi por la vista real. La firma no es lo que se prueba aquí
    (la cubre test_billing.py), así que se da por válida."""
    event = {
        "event": "transaction.updated",
        "data": {"transaction": {"id": tx_id, "reference": reference, "status": status}},
    }
    with patch("billing.views.wompi_service.verify_webhook_signature", return_value=True):
        resp = APIClient().post(WEBHOOK_URL, event, format="json")
    assert resp.status_code == 200
    return resp


def _expired_trial_with_pending_charge():
    """Prueba vencida con tarjeta y un cobro de fin de prueba que Wompi dejó
    PENDING: el punto de partida real de los dos agujeros."""
    tenant, user = _admin(billing_status="trial", trial_ends_at=timezone.now() - timedelta(days=1))
    _card(tenant)
    with patch.object(
        services.wompi_service,
        "charge_payment_source",
        return_value={"id": "wompi-tx-pendiente", "status": "PENDING"},
    ):
        tasks.process_expired_trial(str(tenant.id))
    payment = Payment.objects.get(tenant=tenant)
    assert payment.status == Payment.Status.PENDING
    return tenant, user, payment


def _licensed_with_pending_charge():
    tenant, user, payment = _expired_trial_with_pending_charge()
    license_code = _activate(user, f"LIC{tenant.pk.hex[:8].upper()}")
    tenant.refresh_from_db()
    assert (tenant.billing_status, tenant.next_billing_date) == ("active", None)
    return tenant, user, payment, license_code


def _dispatched_on(offset):
    """Ids que el dispatcher mensual despacharía `offset` días después de hoy."""
    real_localdate = timezone.localdate

    def shifted(value=None, timezone=None):
        if value is not None:
            return real_localdate(value, timezone)
        return real_localdate(timezone=timezone) + timedelta(days=offset)

    with (
        patch("django.utils.timezone.localdate", shifted),
        patch.object(tasks.charge_single_tenant, "delay") as delay,
    ):
        tasks.charge_monthly_subscriptions()
    return {call.args[0] for call in delay.call_args_list}


def _marker_records(caplog):
    return [
        record
        for record in caplog.records
        if record.name == "billing.services"
        and services.DOUBLE_PAYMENT_LOG_MARKER in record.getMessage()
    ]


class TestHasActiveLicense:
    def test_a_redeemed_license_covers_the_tenant(self):
        tenant, user = _admin()
        _activate(user, "CUBRE1")
        tenant.refresh_from_db()

        assert services.has_active_license(tenant) is True

    def test_no_redeemed_license_means_no_coverage(self):
        """El estado de una licencia sin el canje no cuenta: puede ser un tenant
        editado a mano."""
        tenant, _ = _admin()
        services.activate_license(tenant, "profesional")

        assert services.has_active_license(tenant) is False

    def test_a_cancelled_account_is_not_covered(self):
        tenant, user = _admin()
        _activate(user, "CUBRE2")
        tenant.refresh_from_db()
        services.apply_cancellation(tenant)

        assert services.has_active_license(tenant) is False

    def test_a_tenant_on_a_paid_cycle_is_covered_by_the_payment_not_the_license(self):
        tenant, user = _admin()
        _activate(user, "CUBRE3")
        Tenant.objects.filter(pk=tenant.pk).update(
            next_billing_date=date.today() + timedelta(days=10)
        )
        tenant.refresh_from_db()

        assert services.has_active_license(tenant) is False


class TestDeletingTheCard:
    def test_a_licensed_tenant_keeps_its_status_and_can_still_write(self):
        tenant, user = _admin(billing_status="trial")
        _card(tenant)
        _activate(user, "TARJETA1")

        resp = _client(user).delete(PAYMENT_METHOD_URL)

        assert resp.status_code == 204
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date is None
        assert _client(user).post(SYNC_URL, {}, format="json").status_code == 200

    def test_without_a_license_the_only_card_still_marks_past_due(self):
        tenant, user = _admin(
            billing_status="active", next_billing_date=date.today() + timedelta(days=12)
        )
        _card(tenant)

        resp = _client(user).delete(PAYMENT_METHOD_URL)

        assert resp.status_code == 204
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_a_trial_tenant_stays_in_trial(self):
        tenant, user = _admin(
            billing_status="trial", trial_ends_at=timezone.now() + timedelta(days=5)
        )
        _card(tenant)

        _client(user).delete(PAYMENT_METHOD_URL)

        tenant.refresh_from_db()
        assert tenant.billing_status == "trial"

    def test_a_licensed_tenant_with_a_scheduled_cancellation_is_untouched(self):
        tenant, user = _admin(billing_status="trial")
        _card(tenant)
        _activate(user, "TARJETA2")
        tenant.refresh_from_db()
        services.schedule_cancellation(tenant)
        effective = tenant.cancellation_effective_at

        _client(user).delete(PAYMENT_METHOD_URL)

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.cancellation_effective_at == effective


class TestLateResultOfAChargeFromBeforeTheLicense:
    @pytest.mark.parametrize("final_status", ["DECLINED", "VOIDED", "ERROR"])
    def test_a_late_decline_does_not_downgrade_the_licensed_tenant(self, final_status):
        tenant, user, payment, _ = _licensed_with_pending_charge()

        _webhook(payment.wompi_reference, final_status)

        payment.refresh_from_db()
        assert payment.status == Payment.Status.DECLINED
        assert payment.wompi_transaction_id == "wompi-tx-tardio"
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date is None
        assert _client(user).post(SYNC_URL, {}, format="json").status_code == 200

    def test_a_late_approval_does_not_start_a_billing_cycle(self, caplog):
        tenant, _, payment, license_code = _licensed_with_pending_charge()

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _webhook(payment.wompi_reference, "APPROVED")

        payment.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED
        assert payment.wompi_transaction_id == "wompi-tx-tardio"
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date is None
        assert tenant.cancellation_effective_at is None
        assert str(tenant.id) not in _dispatched_on(30)
        assert str(tenant.id) not in _dispatched_on(60)

        [record] = _marker_records(caplog)
        assert record.levelno == logging.ERROR
        message = record.getMessage()
        for expected in (
            f"[{services.DOUBLE_PAYMENT_LOG_MARKER}]",
            f"tenant={tenant.pk}",
            f"payment={payment.pk}",
            f"reference={payment.wompi_reference}",
            "wompi_tx=wompi-tx-tardio",
            "covered_by=license",
            f"license={license_code.pk}",
            "license_plan=profesional",
        ):
            assert expected in message
        # El código de la licencia no se escribe en el log, solo su id.
        assert license_code.code not in message
        assert record.billing_double_payment["covered_by"] == "license"
        assert record.billing_double_payment["payment_ids"] == [str(payment.pk)]

    def test_a_repeated_late_approval_is_flagged_once(self, caplog):
        _, _, payment, _ = _licensed_with_pending_charge()

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _webhook(payment.wompi_reference, "APPROVED")
            _webhook(payment.wompi_reference, "APPROVED")

        assert len(_marker_records(caplog)) == 1

    def test_an_overlapping_paid_period_is_still_flagged_as_a_double_payment(self, caplog):
        """Con licencia y además otro pago aprobado en el mismo período, salen
        las dos líneas: la de la licencia y la del doble cobro de siempre."""
        tenant, _, payment, _ = _licensed_with_pending_charge()
        retry = Payment.objects.create(
            tenant=tenant,
            amount_in_cents=payment.amount_in_cents,
            status=Payment.Status.APPROVED,
            wompi_reference="TC-REINTENTO-LIC",
            wompi_transaction_id="wompi-tx-reintento",
            period_start=payment.period_start,
            period_end=payment.period_end,
        )

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _webhook(payment.wompi_reference, "APPROVED")

        messages = [record.getMessage() for record in _marker_records(caplog)]
        assert len(messages) == 2
        assert any("covered_by=license" in message for message in messages)
        assert any(f"other_payment={retry.pk}" in message for message in messages)


class TestLateResultWithoutALicenseIsUnchanged:
    def test_a_late_decline_still_marks_past_due_and_schedules_the_retry(self):
        tenant, _, payment = _expired_trial_with_pending_charge()

        _webhook(payment.wompi_reference, "DECLINED")

        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"
        assert tenant.next_billing_date is not None
        assert str(tenant.id) in _dispatched_on(1)

    def test_a_late_approval_still_starts_the_paid_period(self, caplog):
        tenant, _, payment = _expired_trial_with_pending_charge()

        with caplog.at_level(logging.ERROR, logger="billing.services"):
            _webhook(payment.wompi_reference, "APPROVED")

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.trial_ends_at is None
        assert tenant.next_billing_date is not None
        assert str(tenant.id) in _dispatched_on(30)
        assert _marker_records(caplog) == []
