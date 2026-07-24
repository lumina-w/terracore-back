"""Tests de la capa de servicio de billing (billing/services.py).

Separado de test_billing.py (superficie HTTP) y test_billing_tasks.py (tareas
Celery) porque esos dos mockean `process_charge` entero, que es justamente la
función que aquí se ejercita de verdad. Lo único que se mockea es la llamada de
red a Wompi.
"""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from billing import services
from billing.models import Payment, PaymentMethod
from core.models import Tenant
from django.utils import timezone

pytestmark = pytest.mark.django_db

SEMILLA_CENTS = 250_000_000


def _tenant(**overrides):
    defaults = {
        'name': 'ChargeTest',
        'plan': 'semilla',
        'billing_status': 'trial',
        'active': True,
    }
    defaults.update(overrides)
    return Tenant.objects.create(**defaults)


def _payment_method(tenant):
    return PaymentMethod.objects.create(
        tenant=tenant,
        wompi_token='tok_test',
        last_four='4242',
        card_brand='VISA',
    )


def _wompi_returns(status, tx_id='wompi-tx-1'):
    return patch.object(
        services.wompi_service,
        'charge_card',
        return_value={'id': tx_id, 'status': status},
    )


class TestProcessChargeApproved:
    def test_creates_approved_payment(self):
        tenant = _tenant()
        _payment_method(tenant)

        with _wompi_returns('APPROVED') as charge:
            payment = services.process_charge(tenant)

        charge.assert_called_once()
        assert payment.status == Payment.Status.APPROVED
        assert payment.wompi_transaction_id == 'wompi-tx-1'
        assert payment.amount_in_cents == SEMILLA_CENTS
        assert payment.wompi_reference.startswith(f'TC-{tenant.id}-')

        payment.refresh_from_db()
        assert payment.status == Payment.Status.APPROVED

    def test_activates_tenant_and_advances_billing_date_30_days(self):
        tenant = _tenant(billing_status='trial')
        _payment_method(tenant)
        today = date.today()

        with _wompi_returns('APPROVED'):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.billing_status == 'active'
        assert tenant.next_billing_date == today + timedelta(days=30)

    def test_clears_trial_end_on_approval(self):
        tenant = _tenant(billing_status='trial')
        tenant.trial_ends_at = timezone.now() + timedelta(days=3)
        tenant.save(update_fields=['trial_ends_at'])
        _payment_method(tenant)

        with _wompi_returns('APPROVED'):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.trial_ends_at is None

    def test_payment_period_covers_30_days(self):
        tenant = _tenant()
        _payment_method(tenant)
        today = date.today()

        with _wompi_returns('APPROVED'):
            payment = services.process_charge(tenant)

        assert payment.period_start == today
        assert payment.period_end == today + timedelta(days=30)


class TestProcessChargeDeclined:
    def test_marks_payment_declined_and_tenant_past_due(self):
        tenant = _tenant(billing_status='active')
        _payment_method(tenant)

        with _wompi_returns('DECLINED', tx_id='wompi-tx-2'):
            payment = services.process_charge(tenant)

        assert payment.status == Payment.Status.DECLINED
        assert payment.wompi_transaction_id == 'wompi-tx-2'

        tenant.refresh_from_db()
        assert tenant.billing_status == 'past_due'

    def test_does_not_advance_billing_date_on_decline(self):
        tenant = _tenant(billing_status='active')
        _payment_method(tenant)

        with _wompi_returns('DECLINED'):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.next_billing_date is None

    def test_any_non_approved_status_is_treated_as_declined(self):
        """services.py:73 es un `else` pelado, no una lista de estados.

        Cualquier estado que no sea APPROVED (incluido PENDING, que en Wompi es
        no terminal) marca el pago como declinado y al tenant como moroso. Ojo:
        WompiWebhookView NO hace lo mismo — ahí un PENDING no cambia nada. Ver
        test_billing.py::TestWompiWebhookOtherStatuses. Los dos caminos llevan
        al mismo negocio y discrepan; este test fija el comportamiento actual.
        """
        tenant = _tenant(billing_status='active')
        _payment_method(tenant)

        with _wompi_returns('PENDING'):
            payment = services.process_charge(tenant)

        assert payment.status == Payment.Status.DECLINED
        tenant.refresh_from_db()
        assert tenant.billing_status == 'past_due'


class TestProcessChargeWompiError:
    def test_network_error_marks_payment_error_and_tenant_past_due(self):
        tenant = _tenant(billing_status='active')
        _payment_method(tenant)

        with patch.object(
            services.wompi_service, 'charge_card',
            side_effect=RuntimeError('Wompi connection error'),
        ):
            payment = services.process_charge(tenant)

        assert payment.status == Payment.Status.ERROR
        tenant.refresh_from_db()
        assert tenant.billing_status == 'past_due'


class TestProcessChargeWithoutPaymentMethod:
    """El tenant sin método de pago: comportamiento ACTUAL, defectuoso.

    ⚠️ ESTOS TESTS FIJAN UN BUG CONOCIDO, NO EL COMPORTAMIENTO DESEADO.

    `process_charge` lanza ValueError en services.py:34-37 ANTES de crear el
    Payment y ANTES de tocar `billing_status`. `charge_single_tenant` atrapa esa
    excepción (tasks.py:111-113), la loguea y devuelve 'error' sin cambiar nada.
    Como `next_billing_date` tampoco avanza, al día siguiente el filtro
    `next_billing_date=date.today()` de charge_monthly_subscriptions ya no
    encuentra al tenant y NO se reintenta nunca más.

    Efecto neto: un cliente que borra su tarjeta (DELETE
    /api/v1/billing/payment-method/, que no toca el estado de facturación)
    conserva el servicio activo indefinidamente y gratis.

    El arreglo pertenece al bloque de Área 6. Cuando se corrija, estos tests
    DEBEN fallar: eso es la señal de que el fix funcionó, y hay que reescribirlos
    para el comportamiento nuevo.
    """

    def test_raises_value_error(self):
        tenant = _tenant(billing_status='active')
        assert not PaymentMethod.objects.filter(tenant=tenant).exists()

        with pytest.raises(ValueError, match='no tiene método de pago'):
            services.process_charge(tenant)

    def test_billing_status_is_left_untouched(self):
        """⚠️ Comportamiento actual a corregir: debería pasar a past_due."""
        tenant = _tenant(billing_status='active')

        with pytest.raises(ValueError):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.billing_status == 'active'

    def test_next_billing_date_does_not_advance(self):
        """⚠️ Comportamiento actual a corregir: por esto no hay reintento."""
        today = date.today()
        tenant = _tenant(billing_status='active', next_billing_date=today)

        with pytest.raises(ValueError):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.next_billing_date == today

    def test_no_payment_row_is_created(self):
        """⚠️ Comportamiento actual: no queda rastro en la tabla de pagos."""
        tenant = _tenant(billing_status='active')

        with pytest.raises(ValueError):
            services.process_charge(tenant)

        assert Payment.objects.filter(tenant=tenant).count() == 0
