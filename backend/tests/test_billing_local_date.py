"""Billing y `validate_not_future` toman "hoy" del reloj de Django, en hora de Bogotá.

Usaban `date.today()`, un segundo reloj aparte de `timezone.now()`, que el
resto de billing ya usa (la fecha de fin de prueba, el webhook). Hoy los dos
coinciden porque Django exporta `TZ=America/Bogota` al arrancar, pero
`date.today()` depende de esa variable del proceso y no del reloj de Django.
Con `timezone.localdate()` "hoy" sale del mismo `timezone.now()`, en la zona
de `TIME_ZONE`.

El reloj se fija en un instante en que UTC y Bogotá caen en días distintos:
2026-10-01 02:00 UTC es 2026-09-30 21:00 en Bogotá. "Hoy" tiene que ser el 30.
"""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from rest_framework import serializers

from billing import services, tasks
from billing.models import Payment, PaymentMethod
from core.models import Tenant
from core.validators import validate_not_future

pytestmark = pytest.mark.django_db

NOW_UTC = datetime(2026, 10, 1, 2, 0, tzinfo=UTC)
BOGOTA_TODAY = date(2026, 9, 30)
UTC_TODAY = date(2026, 10, 1)


@pytest.fixture
def clock():
    with patch("django.utils.timezone.now", return_value=NOW_UTC):
        yield


def _tenant(**fields):
    defaults = {"name": "Reloj", "plan": "semilla", "billing_status": "active", "active": True}
    return Tenant.objects.create(**{**defaults, **fields})


class TestServicesUseTheLocalDate:
    def test_a_failed_trial_charge_is_retried_the_next_bogota_day(self, clock):
        tenant = _tenant(billing_status="trial", trial_ends_at=NOW_UTC - timedelta(days=1))

        services.mark_charge_failed(tenant)

        tenant.refresh_from_db()
        assert tenant.next_billing_date == BOGOTA_TODAY + timedelta(days=1)

    def test_the_cancellation_notice_counts_from_the_bogota_day(self, clock):
        tenant = _tenant()

        services.schedule_cancellation(tenant)

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at == BOGOTA_TODAY + timedelta(days=30)

    def test_a_charge_covers_the_period_from_the_bogota_day(self, clock):
        tenant = _tenant(next_billing_date=BOGOTA_TODAY)
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token="tok_test",
            wompi_payment_source_id=3891,
            last_four="4242",
            card_brand="VISA",
        )

        with patch.object(
            services.wompi_service,
            "charge_payment_source",
            return_value={"id": "wompi-tx-reloj", "status": "APPROVED"},
        ):
            payment = services.process_charge(tenant)

        assert payment.status == Payment.Status.APPROVED
        assert (payment.period_start, payment.period_end) == (
            BOGOTA_TODAY,
            BOGOTA_TODAY + timedelta(days=30),
        )
        tenant.refresh_from_db()
        assert tenant.next_billing_date == BOGOTA_TODAY + timedelta(days=30)


class TestTasksUseTheLocalDate:
    def test_the_monthly_dispatcher_charges_what_is_due_on_the_bogota_day(self, clock):
        due = _tenant(name="Vence hoy", next_billing_date=BOGOTA_TODAY)
        _tenant(name="Vence mañana", next_billing_date=UTC_TODAY)

        with patch.object(tasks.charge_single_tenant, "delay") as delay:
            result = tasks.charge_monthly_subscriptions()

        assert result == {"dispatched": 1}
        assert delay.call_args.args[0] == str(due.id)

    def test_a_single_charge_rechecks_against_the_bogota_day(self, clock):
        due = _tenant(name="Vence hoy", next_billing_date=BOGOTA_TODAY)
        tomorrow = _tenant(name="Vence mañana", next_billing_date=UTC_TODAY)
        approved = Payment(tenant=due, status=Payment.Status.APPROVED)

        with patch.object(tasks.services, "process_charge", return_value=approved) as charge:
            charged = tasks.charge_single_tenant(str(due.id))
            skipped = tasks.charge_single_tenant(str(tomorrow.id))

        charge.assert_called_once()
        assert charged["status"] == Payment.Status.APPROVED
        assert skipped == {"tenant_id": str(tomorrow.id), "skipped": True}

    def test_cancellations_take_effect_on_the_bogota_day(self, clock):
        due = _tenant(name="Efectiva hoy", cancellation_effective_at=BOGOTA_TODAY)
        later = _tenant(name="Efectiva mañana", cancellation_effective_at=UTC_TODAY)

        assert tasks.apply_scheduled_cancellations() == {"applied": 1}

        due.refresh_from_db()
        later.refresh_from_db()
        assert (due.billing_status, later.billing_status) == ("cancelled", "active")


class TestValidateNotFutureUsesTheLocalDate:
    def test_only_dates_after_the_bogota_day_are_the_future(self, clock):
        assert validate_not_future(BOGOTA_TODAY) == BOGOTA_TODAY
        with pytest.raises(serializers.ValidationError):
            validate_not_future(UTC_TODAY)
