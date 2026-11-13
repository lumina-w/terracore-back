"""Cancelación de suscripción: endpoint, ventana de 30 días y tarea diaria."""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.contrib.admin.sites import site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing import tasks
from billing.models import PaymentMethod
from core.admin import TenantAdmin
from core.models import Tenant

pytestmark = pytest.mark.django_db

CANCEL_URL = "/api/v1/billing/cancel/"
STATUS_URL = "/api/v1/billing/status/"
PAYMENT_METHOD_URL = "/api/v1/billing/payment-method/"


def _tenant_with_user(role=User.Role.ADMIN, **tenant_kwargs):
    defaults = {"name": "CancelTest", "plan": "semilla", "billing_status": "active"}
    defaults.update(tenant_kwargs)
    tenant = Tenant.objects.create(**defaults)
    user = User.objects.create_user(
        email=f"{role}_cancel@test.co",
        password="pass1234",
        tenant=tenant,
        role=role,
    )
    return tenant, user


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


class TestCancelEndpoint:
    def test_admin_schedules_cancellation_30_days_out(self):
        tenant, user = _tenant_with_user()

        resp = _client(user).post(CANCEL_URL)

        assert resp.status_code == 200
        assert resp.data["notice_days"] == 30
        assert resp.data["cancellation_effective_at"] == date.today() + timedelta(days=30)

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at == date.today() + timedelta(days=30)

    def test_service_stays_active_until_the_effective_date(self):
        tenant, user = _tenant_with_user()

        _client(user).post(CANCEL_URL)

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.active is True

    def test_non_admin_cannot_cancel(self):
        _, operator = _tenant_with_user(role=User.Role.OPERATOR)

        resp = _client(operator).post(CANCEL_URL)

        assert resp.status_code == 403

    def test_requires_auth(self):
        assert APIClient().post(CANCEL_URL).status_code == 401

    def test_repeating_the_request_does_not_extend_the_window(self):
        tenant, user = _tenant_with_user()
        client = _client(user)

        first = client.post(CANCEL_URL)
        second = client.post(CANCEL_URL)

        assert second.status_code == 200
        assert second.data["cancellation_effective_at"] == first.data["cancellation_effective_at"]

    def test_cannot_cancel_an_already_cancelled_subscription(self):
        _, user = _tenant_with_user(billing_status="cancelled")

        resp = _client(user).post(CANCEL_URL)

        assert resp.status_code == 400
        assert "ya está cancelada" in resp.data["detail"]

    def test_past_due_tenant_can_still_cancel(self):
        """Un moroso debe poder cortar para dejar de acumular cobros, aunque el
        middleware le bloquee el resto de escrituras."""
        tenant, user = _tenant_with_user(billing_status="past_due")

        resp = _client(user).post(CANCEL_URL)

        assert resp.status_code == 200
        tenant.refresh_from_db()
        assert tenant.has_scheduled_cancellation


class TestRevokeCancellation:
    def test_delete_revokes_a_scheduled_cancellation(self):
        tenant, user = _tenant_with_user()
        client = _client(user)
        client.post(CANCEL_URL)

        resp = client.delete(CANCEL_URL)

        assert resp.status_code == 200
        tenant.refresh_from_db()
        assert tenant.has_scheduled_cancellation is False

    def test_delete_without_a_scheduled_cancellation_returns_404(self):
        _, user = _tenant_with_user()

        resp = _client(user).delete(CANCEL_URL)

        assert resp.status_code == 404


class TestStatusExposesCancellation:
    def test_status_includes_cancellation_fields(self):
        _, user = _tenant_with_user()
        client = _client(user)
        client.post(CANCEL_URL)

        resp = client.get(STATUS_URL)

        assert resp.status_code == 200
        assert resp.data["cancellation_effective_at"] == date.today() + timedelta(days=30)
        assert resp.data["cancellation_requested_at"] is not None


class TestBillingSkipsScheduledCancellations:
    def test_dispatcher_does_not_charge_a_cancelling_tenant(self):
        Tenant.objects.create(
            name="Cancelando",
            next_billing_date=date.today(),
            billing_status="active",
            active=True,
            cancellation_effective_at=date.today() + timedelta(days=10),
        )

        with patch.object(tasks.charge_single_tenant, "delay") as delay:
            result = tasks.charge_monthly_subscriptions()

        assert result == {"dispatched": 0}
        delay.assert_not_called()

    def test_overdue_tenant_is_retried_on_later_days(self):
        """Con `next_billing_date=today` exacto, un cobro fallido no se
        reintentaba nunca: al día siguiente ya no coincidía."""
        overdue = Tenant.objects.create(
            name="Vencido hace una semana",
            next_billing_date=date.today() - timedelta(days=7),
            billing_status="past_due",
            active=True,
        )

        with patch.object(tasks.charge_single_tenant, "delay") as delay:
            result = tasks.charge_monthly_subscriptions()

        assert result == {"dispatched": 1}
        assert delay.call_args.args[0] == str(overdue.id)


class TestApplyScheduledCancellationsTask:
    def test_applies_when_the_effective_date_has_arrived(self):
        tenant = Tenant.objects.create(
            name="Vence hoy",
            billing_status="active",
            active=True,
            next_billing_date=date.today(),
            cancellation_effective_at=date.today(),
        )

        result = tasks.apply_scheduled_cancellations()

        assert result == {"applied": 1}
        tenant.refresh_from_db()
        assert tenant.billing_status == "cancelled"
        assert tenant.next_billing_date is None

    def test_does_not_apply_before_the_effective_date(self):
        tenant = Tenant.objects.create(
            name="Vence en 10 dias",
            billing_status="active",
            active=True,
            cancellation_effective_at=date.today() + timedelta(days=10),
        )

        result = tasks.apply_scheduled_cancellations()

        assert result == {"applied": 0}
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"

    def test_is_idempotent(self):
        Tenant.objects.create(
            name="Ya cancelado",
            billing_status="cancelled",
            active=True,
            cancellation_effective_at=date.today() - timedelta(days=3),
        )

        assert tasks.apply_scheduled_cancellations() == {"applied": 0}


class TestDeletingCardMarksPastDue:
    def test_removing_the_card_no_longer_leaves_the_plan_active(self):
        """El agujero original: quitar la tarjeta no tocaba el estado, así que
        el plan seguía activo y el servicio quedaba gratis para siempre."""
        tenant, user = _tenant_with_user()
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token="tok",
            wompi_payment_source_id=3891,
            last_four="4242",
            card_brand="VISA",
        )

        resp = _client(user).delete(PAYMENT_METHOD_URL)

        assert resp.status_code == 204
        tenant.refresh_from_db()
        assert tenant.billing_status == "past_due"

    def test_does_not_downgrade_a_tenant_that_is_already_cancelling(self):
        tenant, user = _tenant_with_user()
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token="tok",
            wompi_payment_source_id=3891,
            last_four="4242",
            card_brand="VISA",
        )
        client = _client(user)
        client.post(CANCEL_URL)

        client.delete(PAYMENT_METHOD_URL)

        tenant.refresh_from_db()
        # Tiene su propio calendario; no se degrada antes de tiempo.
        assert tenant.billing_status == "active"


def _run_admin_action(tenants):
    """Ejecuta la acción del admin sobre esos tenants y devuelve el request."""
    request = RequestFactory().post("/lw-console/core/tenant/")
    request.session = {}
    request._messages = FallbackStorage(request)

    tenant_admin = TenantAdmin(Tenant, site)
    tenant_admin.schedule_cancellation(
        request, Tenant.objects.filter(pk__in=[t.pk for t in tenants])
    )
    return request


class TestAdminCancellationAction:
    def test_action_schedules_the_30_day_notice(self):
        tenant, _ = _tenant_with_user()

        _run_admin_action([tenant])

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at == date.today() + timedelta(days=30)
        assert tenant.cancellation_requested_at is not None
        # El corte llega en la fecha efectiva, no al marcar la cancelación.
        assert tenant.billing_status == "active"
        assert tenant.active is True

    def test_action_does_not_extend_an_existing_window(self):
        effective = date.today() + timedelta(days=3)
        tenant = Tenant.objects.create(
            name="Ya programado",
            billing_status="active",
            cancellation_effective_at=effective,
        )

        _run_admin_action([tenant])

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at == effective

    def test_action_ignores_an_already_cancelled_tenant(self):
        tenant = Tenant.objects.create(name="Cancelado", billing_status="cancelled")

        _run_admin_action([tenant])

        tenant.refresh_from_db()
        assert tenant.cancellation_effective_at is None
        assert tenant.cancellation_requested_at is None

    def test_action_handles_a_mixed_selection(self):
        fresh, _ = _tenant_with_user()
        cancelled = Tenant.objects.create(name="Cancelado", billing_status="cancelled")

        _run_admin_action([fresh, cancelled])

        fresh.refresh_from_db()
        cancelled.refresh_from_db()
        assert fresh.cancellation_effective_at == date.today() + timedelta(days=30)
        assert cancelled.cancellation_effective_at is None


class TestAdminExposesCancellationFields:
    def test_fields_are_visible_and_the_audit_stamp_is_read_only(self):
        tenant_admin = TenantAdmin(Tenant, site)

        assert "cancellation_effective_at" in tenant_admin.list_display
        assert "cancellation_requested_at" in tenant_admin.readonly_fields
        assert "schedule_cancellation" in tenant_admin.actions
