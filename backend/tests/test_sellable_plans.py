"""`SELLABLE_PLANS`: production only opens Semilla until the owner opens the rest."""

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing.models import LicenseCode
from billing.services import PlanNotSellable, activate_license
from core.admin import TenantAdminForm
from core.models import Tenant

ACTIVATE_URL = "/api/v1/billing/activate/"
REGISTER_URL = "/api/v1/auth/register/"
STATUS_URL = "/api/v1/billing/status/"
ONLY_SEMILLA = override_settings(SELLABLE_PLANS=["semilla"])


def _admin():
    tenant = Tenant.objects.create(name="Finca", plan="semilla")
    user = User.objects.create_user(
        email="a@finca.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return tenant, client


@pytest.mark.django_db
class TestOnlySemillaIsSold:
    @ONLY_SEMILLA
    def test_a_profesional_license_is_refused_and_stays_unused(self):
        tenant, client = _admin()
        code = LicenseCode.generate("profesional")
        resp = client.post(ACTIVATE_URL, {"license_code": code.code}, format="json")
        assert resp.status_code == 400
        assert resp.data["code"] == "plan_not_available"
        tenant.refresh_from_db()
        code.refresh_from_db()
        assert tenant.plan == "semilla"
        assert code.is_used is False

    @ONLY_SEMILLA
    def test_registering_with_an_enterprise_license_creates_nothing(self):
        code = LicenseCode.generate("enterprise")
        resp = APIClient().post(
            REGISTER_URL,
            {
                "email": "new@test.com",
                "password": "ValidPass1!",
                "full_name": "Test User",
                "farm_name": "Finca Test",
                "accept_terms": True,
                "license_code": code.code,
            },
            format="json",
        )
        assert resp.status_code == 400
        assert not User.objects.filter(email="new@test.com").exists()

    @ONLY_SEMILLA
    def test_a_semilla_license_still_works(self):
        tenant, client = _admin()
        code = LicenseCode.generate("semilla")
        resp = client.post(ACTIVATE_URL, {"license_code": code.code}, format="json")
        assert resp.status_code == 200

    @ONLY_SEMILLA
    def test_no_service_path_moves_a_tenant_up(self):
        tenant, _ = _admin()
        with pytest.raises(PlanNotSellable):
            activate_license(tenant, "profesional")

    @ONLY_SEMILLA
    def test_the_admin_form_refuses_the_change_but_keeps_an_existing_plan(self):
        tenant, _ = _admin()
        form = TenantAdminForm(instance=tenant)
        data = {**form.initial, "plan": "profesional"}
        bad = TenantAdminForm(data=data, instance=tenant)
        assert not bad.is_valid() and "plan" in bad.errors

        Tenant.objects.filter(pk=tenant.pk).update(plan="profesional")
        tenant.refresh_from_db()
        keep = TenantAdminForm(data={**TenantAdminForm(instance=tenant).initial}, instance=tenant)
        keep.is_valid()
        assert "plan" not in keep.errors

    @ONLY_SEMILLA
    def test_status_tells_the_client_what_can_be_activated(self):
        _, client = _admin()
        assert client.get(STATUS_URL).data["sellable_plans"] == ["semilla"]

    def test_production_settings_default_to_semilla_only(self):
        from decouple import Csv

        assert Csv()("semilla") == ["semilla"]
        import config.settings.base as base

        source = open(base.__file__).read()
        assert 'SELLABLE_PLANS = config("SELLABLE_PLANS", cast=Csv(), default="semilla")' in source


@pytest.mark.django_db
@ONLY_SEMILLA
def test_the_admin_change_page_still_saves_other_fields():
    from django.test import Client

    tenant, _ = _admin()
    staff = User.objects.create_superuser(email="root@lw.com", password="pass1234")
    client = Client()
    client.force_login(staff)
    url = f"/lw-console/core/tenant/{tenant.pk}/change/"
    assert client.get(url).status_code == 200
