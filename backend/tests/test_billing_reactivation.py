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
from billing import services, tasks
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


class TestLicenseRedemptionIsExclusive:
    """Un código se canjea una sola vez aunque lleguen dos canjes a la vez.

    La vista leía el código libre y lo marcaba usado sin bloqueo. Ahora el
    canje vive en `services.redeem_license`, dentro de una transacción y con la
    fila del código bloqueada (`select_for_update`). La base de los tests es
    SQLite, que no bloquea filas: aquí se cubre que el canje toma el bloqueo y
    que un código ya canjeado se rechaza sin 500; la carrera real solo se da en
    PostgreSQL.
    """

    def test_second_redemption_of_the_same_code_is_a_controlled_400(self):
        first_tenant, first_admin = _admin()
        second_tenant, second_admin = _admin()
        LicenseCode.objects.create(code="UNICA1", plan="enterprise")

        first = _client(first_admin).post(ACTIVATE_URL, {"license_code": "unica1"}, format="json")
        second = _client(second_admin).post(ACTIVATE_URL, {"license_code": "UNICA1"}, format="json")

        assert first.status_code == 200
        assert second.status_code == 400
        assert second.json() == {"detail": "Código inválido o ya utilizado."}
        license_code = LicenseCode.objects.get(code="UNICA1")
        assert license_code.used_by == first_tenant
        second_tenant.refresh_from_db()
        assert second_tenant.plan == "semilla"

    def test_redemption_locks_the_code_row(self):
        tenant, _ = _admin()
        LicenseCode.objects.create(code="BLOQUEO1", plan="profesional")
        manager = LicenseCode.objects

        with patch.object(
            manager, "select_for_update", wraps=manager.select_for_update
        ) as select_for_update:
            license_code = services.redeem_license(tenant, "BLOQUEO1")

        select_for_update.assert_called_once_with()
        assert license_code.is_used is True
        assert license_code.used_by == tenant

    def test_a_code_found_used_under_the_lock_changes_nothing(self):
        """Es lo que ve el segundo canje cuando el primero confirma mientras
        espera el bloqueo: el código ya está usado."""
        tenant, _ = _admin(billing_status="past_due")
        LicenseCode.objects.create(code="USADO1", plan="enterprise", is_used=True)

        assert services.redeem_license(tenant, "USADO1") is None
        tenant.refresh_from_db()
        assert (tenant.plan, tenant.billing_status) == ("semilla", "past_due")

    def test_a_non_text_code_is_400_not_500(self):
        _, user = _admin()

        resp = _client(user).post(ACTIVATE_URL, {"license_code": 12345}, format="json")

        assert resp.status_code == 400
        assert isinstance(resp.json()["detail"], str)


REGISTER_URL = "/api/v1/auth/register/"


def _register(email, farm_name, code):
    return APIClient().post(
        REGISTER_URL,
        {
            "email": email,
            "password": "ValidPass1!",
            "full_name": "Registro Con Licencia",
            "farm_name": farm_name,
            "license_code": code,
        },
        format="json",
    )


class TestRegisterRedeemsTheLicenseUnderTheLock:
    """El registro canjeaba el código sin bloqueo: la misma carrera que
    `billing/activate/`. Ahora usa `services.redeem_license`, dentro de la
    transacción del alta."""

    def test_a_code_already_redeemed_is_a_controlled_400_with_nothing_half_created(
        self, mailoutbox
    ):
        LicenseCode.objects.create(code="REGISTRO1", plan="profesional")
        first = _register("primera@licencia.co", "Finca Primera", "registro1")
        assert first.status_code == 201
        first_tenant = User.objects.get(email="primera@licencia.co").tenant
        tenants_before = Tenant.objects.count()

        second = _register("segunda@licencia.co", "Finca Segunda", "REGISTRO1")

        assert second.status_code == 400
        body = second.json()
        assert isinstance(body["detail"], str)
        assert body["errors"] == {"license_code": ["Código de licencia inválido o ya utilizado."]}
        assert not User.objects.filter(email="segunda@licencia.co").exists()
        assert not Tenant.objects.filter(name="Finca Segunda").exists()
        assert Tenant.objects.count() == tenants_before
        assert LicenseCode.objects.get(code="REGISTRO1").used_by == first_tenant

    def test_registration_locks_the_code_row(self, mailoutbox):
        LicenseCode.objects.create(code="REGISTRO2", plan="enterprise")
        manager = LicenseCode.objects

        with patch.object(
            manager, "select_for_update", wraps=manager.select_for_update
        ) as select_for_update:
            resp = _register("bloqueo@licencia.co", "Finca Bloqueo", "REGISTRO2")

        assert resp.status_code == 201
        select_for_update.assert_called_once_with()
        tenant = User.objects.get(email="bloqueo@licencia.co").tenant
        assert (tenant.plan, tenant.billing_status, tenant.trial_ends_at) == (
            "enterprise",
            "active",
            None,
        )
        license_code = LicenseCode.objects.get(code="REGISTRO2")
        assert (license_code.is_used, license_code.used_by) == (True, tenant)
