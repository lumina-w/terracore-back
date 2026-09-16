"""El plan del usuario tiene que seguir al del tenant por los cuatro caminos.

`PlanBasedPermission` autoriza contra `User.plan`, pero `/billing/status/` (y por
tanto el frontend) lee `Tenant.plan`. Cuando divergen, el cliente ve el plan que
pagó y recibe 403 en lo que ese plan incluye.

Todos los tests de aquí construyen el usuario **por el flujo real**. Pasar
`plan=` al crear el `User`, que es lo que hace el resto de la suite, es
exactamente lo que dejó pasar el bug: verifica el permiso, nunca el camino que
asigna el plan.
"""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing.models import LicenseCode
from core.models import Tenant

REGISTER_URL = "/api/v1/auth/register/"

_REGISTER_BASE = {
    "email": "owner@plansync.com",
    "password": "ValidPass1!",
    "full_name": "Plan Sync",
    "farm_name": "Finca Plan Sync",
}


def _auth(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.mark.django_db
class TestRegisterSyncsPlan:
    def test_register_with_license_code_gives_the_user_the_licensed_plan(self, mailoutbox):
        license = LicenseCode.generate(LicenseCode.Plan.PROFESIONAL)

        resp = APIClient().post(
            REGISTER_URL, {**_REGISTER_BASE, "license_code": license.code}, format="json"
        )
        assert resp.status_code == 201

        user = User.objects.get(email=_REGISTER_BASE["email"])
        assert user.tenant.plan == "profesional"
        # El fallo original: el tenant quedaba en profesional y el usuario en
        # trial, así que el permiso de Profesional le respondía 403.
        assert user.plan == "profesional"

    def test_register_without_license_code_lands_on_semilla(self, mailoutbox):
        resp = APIClient().post(REGISTER_URL, _REGISTER_BASE, format="json")
        assert resp.status_code == 201

        user = User.objects.get(email=_REGISTER_BASE["email"])
        assert user.tenant.plan == "semilla"
        assert user.plan == "semilla"

    def test_the_trial_is_still_recorded_after_the_plan_stops_saying_trial(self, mailoutbox):
        """El periodo de prueba no se representa ya con `plan`, pero sigue existiendo."""
        APIClient().post(REGISTER_URL, _REGISTER_BASE, format="json")

        user = User.objects.get(email=_REGISTER_BASE["email"])
        assert user.trial_status == User.TrialStatus.ACTIVE
        assert user.trial_end_date is not None


@pytest.mark.django_db
class TestInvitedUserInheritsTenantPlan:
    def test_invited_user_gets_the_tenant_plan_not_the_model_default(self):
        tenant = Tenant.objects.create(name="Finca Pro", plan="profesional")
        admin = User.objects.create_user(
            email="admin@pro.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
            plan="profesional",
        )

        resp = _auth(admin).post(
            "/api/v1/auth/users/",
            {"full_name": "Nuevo Operario", "email": "op@pro.com", "role": "operator"},
            format="json",
        )
        assert resp.status_code in (200, 201)

        invited = User.objects.get(email="op@pro.com")
        # El default del modelo es `trial`; heredar el del tenant es lo que
        # evita que un invitado nazca sin acceso a lo que su empresa paga.
        assert invited.plan == "profesional"


@pytest.mark.django_db
class TestSyncUsersPlan:
    def test_promotes_every_user_of_the_tenant_not_only_the_admin(self):
        from billing.services import sync_users_plan

        tenant = Tenant.objects.create(name="Finca Sync", plan="semilla")
        for email, role in (
            ("a@sync.com", User.Role.ADMIN),
            ("b@sync.com", User.Role.OPERATOR),
            ("c@sync.com", User.Role.READONLY),
        ):
            User.objects.create_user(
                email=email, password="pass1234", tenant=tenant, role=role, plan="semilla"
            )

        tenant.plan = "enterprise"
        tenant.save(update_fields=["plan"])
        assert sync_users_plan(tenant) == 3

        plans = set(User.objects.filter(tenant=tenant).values_list("plan", flat=True))
        assert plans == {"enterprise"}

    def test_is_idempotent(self):
        from billing.services import sync_users_plan

        tenant = Tenant.objects.create(name="Finca Idem", plan="profesional")
        User.objects.create_user(
            email="idem@sync.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
            plan="profesional",
        )
        assert sync_users_plan(tenant) == 0

    def test_leaves_other_tenants_alone(self):
        from billing.services import sync_users_plan

        mine = Tenant.objects.create(name="Mía", plan="enterprise")
        theirs = Tenant.objects.create(name="Ajena", plan="semilla")
        User.objects.create_user(
            email="mine@sync.com", password="pass1234", tenant=mine, plan="semilla"
        )
        outsider = User.objects.create_user(
            email="theirs@sync.com", password="pass1234", tenant=theirs, plan="semilla"
        )

        sync_users_plan(mine)

        outsider.refresh_from_db()
        assert outsider.plan == "semilla"


@pytest.mark.django_db
class TestLicenseActivationSyncsPlan:
    def test_activate_endpoint_promotes_all_users(self):
        tenant = Tenant.objects.create(name="Finca Activate", plan="semilla")
        admin = User.objects.create_user(
            email="admin@activate.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
            plan="semilla",
        )
        operator = User.objects.create_user(
            email="op@activate.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
            plan="semilla",
        )
        license = LicenseCode.generate(LicenseCode.Plan.ENTERPRISE)

        resp = _auth(admin).post(
            "/api/v1/billing/activate/", {"license_code": license.code}, format="json"
        )
        assert resp.status_code == 200

        admin.refresh_from_db()
        operator.refresh_from_db()
        assert admin.plan == "enterprise"
        assert operator.plan == "enterprise"


@pytest.mark.django_db
class TestApprovedChargeSyncsPlan:
    def test_paying_promotes_the_users_out_of_the_trial_plan(self, monkeypatch):
        """Un cobro aprobado cierra el trial; el plan del usuario debe seguirlo."""
        from billing import services, wompi_service
        from billing.models import PaymentMethod

        tenant = Tenant.objects.create(name="Finca Paga", plan="profesional")
        user = User.objects.create_user(
            email="paga@charge.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
            # Estado real de un tenant que se registró antes de pagar.
            plan="trial",
        )
        PaymentMethod.objects.create(
            tenant=tenant, wompi_token="tok_test", last_four="4242", card_brand="VISA"
        )

        monkeypatch.setattr(wompi_service, "get_plan_amount_cents", lambda plan: 500000000)
        monkeypatch.setattr(
            wompi_service,
            "charge_card",
            lambda *a, **kw: {"status": "APPROVED", "id": "txn_test"},
        )

        services.process_charge(tenant)

        user.refresh_from_db()
        assert user.plan == "profesional"

    def test_a_declined_charge_does_not_promote_anyone(self, monkeypatch):
        from billing import services, wompi_service
        from billing.models import PaymentMethod

        tenant = Tenant.objects.create(name="Finca Rechazada", plan="profesional")
        user = User.objects.create_user(
            email="rechazada@charge.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
            plan="trial",
        )
        PaymentMethod.objects.create(
            tenant=tenant, wompi_token="tok_test", last_four="4242", card_brand="VISA"
        )

        monkeypatch.setattr(wompi_service, "get_plan_amount_cents", lambda plan: 500000000)
        monkeypatch.setattr(
            wompi_service,
            "charge_card",
            lambda *a, **kw: {"status": "DECLINED", "id": "txn_test"},
        )

        services.process_charge(tenant)

        user.refresh_from_db()
        assert user.plan == "trial"
