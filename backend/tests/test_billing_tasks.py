from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from billing import tasks
from billing.models import Payment, PaymentMethod
from core.models import Tenant

pytestmark = pytest.mark.django_db


def _payment_method(tenant):
    return PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token="tok_test",
        wompi_payment_source_id=3891,
        last_four="4242",
        card_brand="VISA",
    )


class TestChargeMonthlyDispatch:
    def test_dispatches_one_subtask_per_eligible_tenant(self):
        due = Tenant.objects.create(
            name="Due", next_billing_date=date.today(), billing_status="active", active=True
        )
        past_due = Tenant.objects.create(
            name="PastDue", next_billing_date=date.today(), billing_status="past_due", active=True
        )
        # Not eligible: billed in the future, inactive, or wrong status.
        Tenant.objects.create(
            name="Future",
            next_billing_date=date.today() + timedelta(days=5),
            billing_status="active",
            active=True,
        )
        Tenant.objects.create(
            name="Inactive", next_billing_date=date.today(), billing_status="active", active=False
        )

        with patch.object(tasks.charge_single_tenant, "delay") as delay:
            result = tasks.charge_monthly_subscriptions()

        assert result == {"dispatched": 2}
        dispatched_ids = {call.args[0] for call in delay.call_args_list}
        assert dispatched_ids == {str(due.id), str(past_due.id)}


class TestChargeSingleTenant:
    def test_charges_eligible_tenant(self):
        tenant = Tenant.objects.create(
            name="T", next_billing_date=date.today(), billing_status="active", active=True
        )
        approved = Payment(tenant=tenant, status=Payment.Status.APPROVED)
        with patch.object(tasks.services, "process_charge", return_value=approved) as charge:
            result = tasks.charge_single_tenant(str(tenant.id))

        charge.assert_called_once()
        assert result["status"] == Payment.Status.APPROVED

    def test_skips_when_no_longer_eligible(self):
        # next_billing_date already advanced (e.g. a duplicate dispatch): must not charge.
        tenant = Tenant.objects.create(
            name="T",
            next_billing_date=date.today() + timedelta(days=30),
            billing_status="active",
            active=True,
        )
        with patch.object(tasks.services, "process_charge") as charge:
            result = tasks.charge_single_tenant(str(tenant.id))

        charge.assert_not_called()
        assert result == {"tenant_id": str(tenant.id), "skipped": True}

    def test_isolates_failure(self):
        tenant = Tenant.objects.create(
            name="T", next_billing_date=date.today(), billing_status="active", active=True
        )
        with patch.object(tasks.services, "process_charge", side_effect=RuntimeError("boom")):
            result = tasks.charge_single_tenant(str(tenant.id))

        assert result == {"tenant_id": str(tenant.id), "status": "error"}


class TestCheckExpiredTrialsDispatch:
    def test_dispatches_only_expired_trials(self):
        expired = Tenant.objects.create(
            name="Expired",
            billing_status="trial",
            active=True,
            trial_ends_at=timezone.now() - timedelta(days=1),
        )
        _payment_method(expired)
        running = Tenant.objects.create(
            name="Active trial",
            billing_status="trial",
            active=True,
            trial_ends_at=timezone.now() + timedelta(days=3),
        )
        _payment_method(running)

        with patch.object(tasks.process_expired_trial, "delay") as delay:
            result = tasks.check_expired_trials()

        assert result == {"dispatched": 1}
        assert delay.call_args.args[0] == str(expired.id)

    def test_skips_expired_trials_without_a_card(self):
        """Sin tarjeta no hay nada que cobrar: no se despacha cada día."""
        Tenant.objects.create(
            name="Expired without card",
            billing_status="trial",
            active=True,
            trial_ends_at=timezone.now() - timedelta(days=1),
        )

        with patch.object(tasks.process_expired_trial, "delay") as delay:
            result = tasks.check_expired_trials()

        assert result == {"dispatched": 0}
        delay.assert_not_called()


class TestProcessExpiredTrial:
    def test_keeps_the_tenant_readable_when_no_payment_method(self):
        """Día 14 sin tarjeta: activo, en `trial` con la prueba vencida, sin cambios.

        Antes pasaba a `active=False` y `cancelled`, y perdía hasta la lectura.
        """
        tenant = Tenant.objects.create(
            name="T",
            billing_status="trial",
            active=True,
            trial_ends_at=timezone.now() - timedelta(days=1),
        )
        with patch.object(tasks.services, "process_charge") as charge:
            result = tasks.process_expired_trial(str(tenant.id))

        charge.assert_not_called()
        tenant.refresh_from_db()
        assert result == {"tenant_id": str(tenant.id), "status": "trial_expired_no_card"}
        assert tenant.active is True
        assert tenant.billing_status == "trial"
        assert tenant.next_billing_date is None

    def test_charges_when_payment_method_present(self):
        tenant = Tenant.objects.create(
            name="T",
            billing_status="trial",
            active=True,
            trial_ends_at=timezone.now() - timedelta(days=1),
        )
        _payment_method(tenant)
        approved = Payment(tenant=tenant, status=Payment.Status.APPROVED)
        with patch.object(tasks.services, "process_charge", return_value=approved) as charge:
            result = tasks.process_expired_trial(str(tenant.id))

        charge.assert_called_once()
        assert result["status"] == Payment.Status.APPROVED

    def test_skips_when_not_trial_anymore(self):
        tenant = Tenant.objects.create(
            name="T",
            billing_status="active",
            active=True,
            trial_ends_at=timezone.now() - timedelta(days=1),
        )
        with patch.object(tasks.services, "process_charge") as charge:
            result = tasks.process_expired_trial(str(tenant.id))

        charge.assert_not_called()
        assert result == {"tenant_id": str(tenant.id), "skipped": True}
