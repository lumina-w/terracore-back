"""Reactivar un tenant deja `billing_status` y las fechas coherentes.

`billing/activate/` solo tocaba `plan`, `trial_ends_at` y `active`: un tenant
cancelado o moroso seguía `cancelled`/`past_due` y quedaba en solo lectura
aunque acabara de activar una licencia. Y `DELETE billing/cancel/` sobre una
cancelación ya aplicada respondía "continúa con normalidad" dejándolo
`cancelled` y sin fecha de cobro.
"""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing import tasks
from billing.models import LicenseCode
from core.models import Tenant

pytestmark = pytest.mark.django_db

ACTIVATE_URL = "/api/v1/billing/activate/"
CANCEL_URL = "/api/v1/billing/cancel/"
SYNC_URL = "/api/v1/sync/"


def _admin(**tenant_kwargs):
    tenant = Tenant.objects.create(name="Reactivar", **tenant_kwargs)
    user = User.objects.create_user(
        email=f"admin-{tenant.pk.hex[:6]}@reactivar.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _write(user):
    """Una escritura cualquiera: un push vacío a `/sync/` responde 200 si la
    cuenta escribe y 403 si `TrialExpiredMiddleware` la deja en solo lectura."""
    return _client(user).post(SYNC_URL, {}, format="json")


def _activate(user, code="REACTIVAR1", plan="profesional"):
    LicenseCode.objects.create(code=code, plan=plan)
    return _client(user).post(ACTIVATE_URL, {"license_code": code}, format="json")


class TestLicenseActivation:
    def test_cancelled_tenant_becomes_active_and_can_write(self):
        yesterday = date.today() - timedelta(days=1)
        tenant, user = _admin(
            billing_status="cancelled",
            cancellation_requested_at=None,
            cancellation_effective_at=yesterday,
        )
        assert _write(user).status_code == 403

        resp = _activate(user)

        assert resp.status_code == 200
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.active is True
        assert tenant.plan == "profesional"
        assert tenant.cancellation_effective_at is None
        assert tenant.cancellation_requested_at is None
        assert _write(user).status_code == 200

    def test_the_cancellation_task_does_not_cancel_it_again(self):
        tenant, user = _admin(
            billing_status="cancelled", cancellation_effective_at=date.today() - timedelta(days=3)
        )
        _activate(user)

        assert tasks.apply_scheduled_cancellations() == {"applied": 0}
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"

    def test_deactivated_trial_comes_back_active(self):
        tenant, user = _admin(
            active=False,
            billing_status="cancelled",
            trial_ends_at=None,
        )

        resp = _activate(user)

        assert resp.status_code == 200
        tenant.refresh_from_db()
        assert (tenant.active, tenant.billing_status, tenant.trial_ends_at) == (
            True,
            "active",
            None,
        )

    def test_past_due_tenant_is_not_charged_after_the_license(self):
        tenant, user = _admin(
            billing_status="past_due", next_billing_date=date.today() - timedelta(days=2)
        )

        _activate(user)

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.next_billing_date is None
        with patch.object(tasks.charge_single_tenant, "delay") as delay:
            assert tasks.charge_monthly_subscriptions() == {"dispatched": 0}
        delay.assert_not_called()

    def test_trial_tenant_leaves_the_trial(self):
        from django.utils import timezone

        tenant, user = _admin(
            billing_status="trial", trial_ends_at=timezone.now() + timedelta(days=5)
        )

        _activate(user)

        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.trial_ends_at is None


class TestRevokeAfterTheCancellationApplied:
    def test_revoking_an_applied_cancellation_is_400_and_changes_nothing(self):
        effective = date.today() - timedelta(days=1)
        tenant, user = _admin(billing_status="cancelled", cancellation_effective_at=effective)

        resp = _client(user).delete(CANCEL_URL)

        assert resp.status_code == 400
        assert isinstance(resp.json()["detail"], str)
        tenant.refresh_from_db()
        assert tenant.billing_status == "cancelled"
        assert tenant.cancellation_effective_at == effective

    def test_revoking_a_pending_cancellation_keeps_working(self):
        tenant, user = _admin(billing_status="active")
        client = _client(user)
        client.post(CANCEL_URL)

        resp = client.delete(CANCEL_URL)

        assert resp.status_code == 200
        tenant.refresh_from_db()
        assert tenant.billing_status == "active"
        assert tenant.cancellation_effective_at is None
