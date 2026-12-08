"""Un tenant inactivo falla cerrado en TenantMiddleware.

`Tenant.active=False` (prueba vencida sin método de pago) dejaba
`request.tenant=None`: `billing/status/` respondía 500 y `auth/users/` filtraba
por `tenant IS NULL`, que son los usuarios sin tenant.
"""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing.models import LicenseCode
from core.models import Tenant
from tests.auth_helpers import refresh_of

STATUS_URL = "/api/v1/billing/status/"
ACTIVATE_URL = "/api/v1/billing/activate/"
USERS_URL = "/api/v1/auth/users/"
ME_URL = "/api/v1/auth/users/me/"
LOGOUT_URL = "/api/v1/auth/logout/"
ANIMALS_URL = "/api/v1/animals/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.fixture
def inactive_admin(db):
    tenant = Tenant.objects.create(name="Finca Apagada", active=False, billing_status="cancelled")
    return User.objects.create_user(
        email="admin@apagada.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )


@pytest.fixture
def staff_without_tenant(db):
    return User.objects.create_user(
        email="staff@terracore.co", password="pass1234", tenant=None, is_staff=True
    )


def test_billing_status_answers_with_the_inactive_state(inactive_admin):
    resp = _client(inactive_admin).get(STATUS_URL)

    assert resp.status_code == 200
    assert resp.data["active"] is False
    assert resp.data["billing_status"] == "cancelled"


def test_me_still_answers(inactive_admin):
    resp = _client(inactive_admin).get(ME_URL)

    assert resp.status_code == 200
    assert resp.data["email"] == "admin@apagada.com"


def test_user_list_is_rejected_and_never_lists_tenantless_users(
    inactive_admin, staff_without_tenant
):
    resp = _client(inactive_admin).get(USERS_URL)

    assert resp.status_code == 403
    assert resp.json()["code"] == "tenant_inactive"
    assert "staff@terracore.co" not in resp.content.decode()


def test_tenant_data_is_rejected_with_a_clear_detail(inactive_admin):
    resp = _client(inactive_admin).get(ANIMALS_URL)

    assert resp.status_code == 403
    body = resp.json()
    assert body["code"] == "tenant_inactive"
    assert isinstance(body["detail"], str) and body["detail"]


def test_writes_to_allowed_read_paths_are_rejected(inactive_admin):
    """`me/` y `billing/status/` pasan solo para leer."""
    resp = _client(inactive_admin).patch(ME_URL, {"phone": "300"}, format="json")

    assert resp.status_code == 403
    assert resp.json()["code"] == "tenant_inactive"


def test_logout_still_works(inactive_admin):
    login = APIClient().post(
        "/api/v1/auth/login/", {"email": "admin@apagada.com", "password": "pass1234"}
    )
    resp = _client(inactive_admin).post(LOGOUT_URL, {"refresh": refresh_of(login)})

    assert resp.status_code == 205


def test_activating_a_license_reactivates_the_tenant(inactive_admin):
    LicenseCode.objects.create(code="REACTIVAR123", plan="profesional")

    resp = _client(inactive_admin).post(
        ACTIVATE_URL, {"license_code": "REACTIVAR123"}, format="json"
    )

    assert resp.status_code == 200
    inactive_admin.tenant.refresh_from_db()
    assert inactive_admin.tenant.active is True
    assert _client(inactive_admin).get(ANIMALS_URL).status_code == 200


def test_active_tenant_is_unaffected(db):
    tenant = Tenant.objects.create(name="Finca Activa")
    admin = User.objects.create_user(
        email="admin@activa.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )

    assert _client(admin).get(USERS_URL).status_code == 200
    assert _client(admin).get(STATUS_URL).status_code == 200
