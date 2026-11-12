"""El plan contratado tiene que quedar en `Tenant.plan` por cada camino real.

`Tenant.plan` es la única fuente del plan: `PlanBasedPermission`,
`tenant_plan_level()` y los topes de usuarios y sedes leen de ahí, y
`/billing/status/` es lo que devuelve al cliente. Si un camino de alta o de
cobro no lo deja bien, el cliente paga un plan y recibe 403 en lo que ese plan
incluye.

Esta cobertura existía como `test_plan_sync.py` y se borró en #163 junto con
`User.plan` y `sync_users_plan`. Lo que verificaba de aquel espejo ya no aplica;
lo que verificaba de los caminos sí, y es lo que se conserva aquí contra
`Tenant.plan`.

Los tests construyen el tenant **por el flujo real** (el endpoint, el servicio).
Crear el `Tenant` con `plan=` directamente, que es lo que hace el resto de la
suite, verifica el permiso pero nunca el paso que asigna el plan.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing.models import LicenseCode, PaymentMethod
from core.models import Tenant

REGISTER_URL = "/api/v1/auth/register/"
GOOGLE_URL = "/api/v1/auth/google/"
ACTIVATE_URL = "/api/v1/billing/activate/"
USERS_URL = "/api/v1/auth/users/"

GOOGLE_CLIENT = "terracore.apps.googleusercontent.com"

_REGISTER_BASE = {
    "email": "owner@planassign.com",
    "password": "ValidPass1!",
    "full_name": "Plan Assign",
    "farm_name": "Finca Plan Assign",
}


def _auth(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _tenant_of(email):
    return User.objects.get(email=email).tenant


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def _google_responses(email):
    """Encadena las dos llamadas del serializer: tokeninfo, luego userinfo."""
    tokeninfo = _Resp({"aud": GOOGLE_CLIENT, "email": email, "email_verified": "true"})

    def _get(url, **kwargs):
        if "tokeninfo" in url:
            return tokeninfo
        return _Resp({"name": "Ana Google"})

    return _get


@pytest.mark.django_db
class TestRegisterLeavesThePlanOnTheTenant:
    def test_register_without_license_code_lands_on_semilla(self, mailoutbox):
        resp = APIClient().post(REGISTER_URL, _REGISTER_BASE, format="json")
        assert resp.status_code == 201

        assert _tenant_of(_REGISTER_BASE["email"]).plan == "semilla"

    def test_register_with_license_code_lands_on_the_licensed_plan(self, mailoutbox):
        license = LicenseCode.generate(LicenseCode.Plan.PROFESIONAL)

        resp = APIClient().post(
            REGISTER_URL, {**_REGISTER_BASE, "license_code": license.code}, format="json"
        )
        assert resp.status_code == 201

        tenant = _tenant_of(_REGISTER_BASE["email"])
        assert tenant.plan == "profesional"
        # El código canjeado paga el plan: el tenant nace activo, no en prueba.
        assert tenant.billing_status == "active"

        license.refresh_from_db()
        assert license.is_used is True
        assert license.used_by == tenant

    def test_an_invalid_license_code_creates_no_tenant_at_all(self, mailoutbox):
        resp = APIClient().post(
            REGISTER_URL, {**_REGISTER_BASE, "license_code": "NOEXISTE"}, format="json"
        )
        assert resp.status_code == 400
        # El alta es atómica: un código inválido no puede dejar un tenant
        # huérfano en semilla.
        assert not Tenant.objects.filter(name=_REGISTER_BASE["farm_name"]).exists()

    def test_the_trial_is_recorded_on_the_user_not_as_a_plan(self, mailoutbox):
        """No existe un plan `trial`: la prueba se guarda aparte del plan."""
        APIClient().post(REGISTER_URL, _REGISTER_BASE, format="json")

        user = User.objects.get(email=_REGISTER_BASE["email"])
        assert user.trial_status == User.TrialStatus.ACTIVE
        assert user.trial_end_date is not None
        assert user.tenant.plan == "semilla"


@pytest.mark.django_db
class TestGoogleSignUpLeavesThePlanOnTheTenant:
    def test_a_new_google_account_lands_on_semilla(self, settings):
        settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [GOOGLE_CLIENT]

        with patch("accounts.serializers.http_requests.get", _google_responses("ana@gmail.com")):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 200

        # Google no canjea licencia: su alta es el mismo semilla del registro
        # normal, no el default del modelo por accidente.
        assert _tenant_of("ana@gmail.com").plan == "semilla"

    def test_signing_in_again_does_not_reset_an_upgraded_plan(self, settings):
        settings.GOOGLE_OAUTH_ALLOWED_CLIENT_IDS = [GOOGLE_CLIENT]
        tenant = Tenant.objects.create(name="Finca Google Pro", plan="enterprise")
        User.objects.create_user(
            email="pro@gmail.com", password=None, tenant=tenant, role=User.Role.ADMIN
        )

        with patch("accounts.serializers.http_requests.get", _google_responses("pro@gmail.com")):
            resp = APIClient().post(GOOGLE_URL, {"access_token": "t"})
        assert resp.status_code == 200

        tenant.refresh_from_db()
        assert tenant.plan == "enterprise"


@pytest.mark.django_db
class TestAdminCreatedUserDoesNotTouchThePlan:
    def test_inviting_a_user_leaves_the_tenant_plan_untouched(self):
        tenant = Tenant.objects.create(name="Finca Pro", plan="profesional")
        admin = User.objects.create_user(
            email="admin@pro.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
        )

        resp = _auth(admin).post(
            USERS_URL,
            {"full_name": "Nuevo Operario", "email": "op@pro.com", "role": "operator"},
            format="json",
        )
        assert resp.status_code in (200, 201)

        tenant.refresh_from_db()
        assert tenant.plan == "profesional"

    def test_the_invited_user_carries_no_plan_of_its_own(self):
        """El plan vive solo en el tenant; un espejo en `User` es lo que #163 quitó."""
        tenant = Tenant.objects.create(name="Finca Sin Espejo", plan="enterprise")
        admin = User.objects.create_user(
            email="admin@espejo.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
        )

        _auth(admin).post(
            USERS_URL,
            {"full_name": "Operario", "email": "op@espejo.com", "role": "operator"},
            format="json",
        )

        invited = User.objects.get(email="op@espejo.com")
        assert not hasattr(invited, "plan")
        assert invited.tenant.plan == "enterprise"


@pytest.mark.django_db
class TestLicenseActivationLeavesThePlanOnTheTenant:
    def _tenant_with_admin(self, name, plan="semilla"):
        tenant = Tenant.objects.create(name=name, plan=plan)
        admin = User.objects.create_user(
            email=f"admin@{name.replace(' ', '').lower()}.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
        )
        return tenant, admin

    def test_activating_a_code_promotes_the_tenant(self):
        tenant, admin = self._tenant_with_admin("Activate")
        tenant.trial_ends_at = timezone.now() + timedelta(days=3)
        tenant.save(update_fields=["trial_ends_at"])
        license = LicenseCode.generate(LicenseCode.Plan.ENTERPRISE)

        resp = _auth(admin).post(ACTIVATE_URL, {"license_code": license.code}, format="json")
        assert resp.status_code == 200
        assert resp.data["plan"] == "enterprise"

        tenant.refresh_from_db()
        assert tenant.plan == "enterprise"
        # Canjear cierra la prueba: el plan pasa a estar pagado.
        assert tenant.trial_ends_at is None
        assert tenant.active is True

    def test_the_promotion_reaches_every_user_of_the_tenant(self):
        """Ya no hay que sincronizar nada: el operario gatea contra el mismo tenant."""
        tenant, admin = self._tenant_with_admin("Reach")
        operator = User.objects.create_user(
            email="op@reach.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
        )
        license = LicenseCode.generate(LicenseCode.Plan.ENTERPRISE)

        _auth(admin).post(ACTIVATE_URL, {"license_code": license.code}, format="json")

        operator.refresh_from_db()
        assert operator.tenant.plan == "enterprise"
        assert operator.subscription_status == "active"

    def test_a_used_code_does_not_change_the_plan(self):
        tenant, admin = self._tenant_with_admin("Usado")
        license = LicenseCode.generate(LicenseCode.Plan.ENTERPRISE)
        license.is_used = True
        license.save(update_fields=["is_used"])

        resp = _auth(admin).post(ACTIVATE_URL, {"license_code": license.code}, format="json")
        assert resp.status_code == 400

        tenant.refresh_from_db()
        assert tenant.plan == "semilla"

    def test_a_non_admin_cannot_change_the_plan(self):
        tenant, _ = self._tenant_with_admin("NoAdmin")
        operator = User.objects.create_user(
            email="op@noadmin.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
        )
        license = LicenseCode.generate(LicenseCode.Plan.ENTERPRISE)

        resp = _auth(operator).post(ACTIVATE_URL, {"license_code": license.code}, format="json")
        assert resp.status_code == 403

        tenant.refresh_from_db()
        assert tenant.plan == "semilla"


@pytest.mark.django_db
class TestApprovedChargeLeavesThePlanOnTheTenant:
    def _tenant_with_card(self, name, plan):
        tenant = Tenant.objects.create(name=name, plan=plan, billing_status="trial", active=True)
        tenant.trial_ends_at = timezone.now() + timedelta(days=3)
        tenant.save(update_fields=["trial_ends_at"])
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token="tok_test",
            wompi_payment_source_id=3891,
            last_four="4242",
            card_brand="VISA",
        )
        return tenant

    def _wompi_returns(self, status):
        from billing import services

        return patch.object(
            services.wompi_service,
            "charge_payment_source",
            return_value={"id": "wompi-tx-plan", "status": status},
        )

    def test_an_approved_charge_keeps_the_plan_and_closes_the_trial(self):
        """El cobro cierra la prueba del plan que ya se estaba probando, no lo cambia."""
        from billing import services

        tenant = self._tenant_with_card("Finca Paga", "profesional")

        with self._wompi_returns("APPROVED"):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.plan == "profesional"
        assert tenant.billing_status == "active"
        assert tenant.trial_ends_at is None

    def test_a_declined_charge_does_not_downgrade_the_plan(self):
        from billing import services

        tenant = self._tenant_with_card("Finca Rechazada", "enterprise")

        with self._wompi_returns("DECLINED"):
            services.process_charge(tenant)

        tenant.refresh_from_db()
        assert tenant.plan == "enterprise"
        assert tenant.billing_status == "past_due"
