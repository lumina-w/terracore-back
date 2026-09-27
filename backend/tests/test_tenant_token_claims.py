"""Un `tenant_id` malo en un JWT firmado es una credencial mala: 401.

Antes, `TenantMiddleware` filtraba `User` con ese valor. Uno que no es UUID
lanzaba ValidationError y respondía 500; uno inexistente dejaba
`request.tenant=None` y la vista decidía: `billing/status/` respondía 500 y
`auth/users/` filtraba por `tenant IS NULL`, que son los usuarios sin tenant.
"""

import uuid

import pytest
from django.test import Client
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

PROTECTED_URLS = [
    "/api/v1/animals/",
    "/api/v1/billing/status/",
    "/api/v1/auth/users/me/",
    "/api/v1/auth/users/",
    "/api/v1/sync/",
    "/api/v1/dashboard/",
]


@pytest.fixture
def admin(db):
    tenant = Tenant.objects.create(name="Finca Token")
    return User.objects.create_user(
        email="admin@token.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def staff_without_tenant(db):
    return User.objects.create_user(
        email="staff@terracore.co", password="pass1234", tenant=None, is_staff=True
    )


def _client(user, tenant_id):
    token = CustomTokenObtainPairSerializer.get_token(user).access_token
    token["tenant_id"] = tenant_id
    client = APIClient(raise_request_exception=False)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


def _bad_tenant_ids(admin):
    other = Tenant.objects.create(name="Otra finca")
    return {
        "no-uuid": "not-a-uuid",
        "numero": 12345,
        "vacio": "",
        "inexistente": str(uuid.uuid4()),
        "de-otro-tenant": str(other.pk),
    }


@pytest.mark.parametrize("url", PROTECTED_URLS)
@pytest.mark.parametrize("case", ["no-uuid", "numero", "vacio", "inexistente", "de-otro-tenant"])
def test_invalid_tenant_claim_is_401_not_500(admin, url, case):
    tenant_id = _bad_tenant_ids(admin)[case]

    resp = _client(admin, tenant_id).get(url)

    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == "token_not_valid"
    assert isinstance(body["detail"], str) and body["detail"]


def test_invalid_tenant_claim_never_lists_tenantless_users(admin, staff_without_tenant):
    resp = _client(admin, str(uuid.uuid4())).get("/api/v1/auth/users/")

    assert resp.status_code == 401
    assert "staff@terracore.co" not in resp.content.decode()


def test_invalid_tenant_claim_on_writes_is_401(admin):
    resp = _client(admin, "not-a-uuid").post("/api/v1/sync/", {}, format="json")

    assert resp.status_code == 401


def test_public_endpoints_ignore_a_bad_tenant_claim(admin):
    """Login y el resto de rutas públicas no dependen del tenant: un header viejo
    no debe impedir volver a iniciar sesión."""
    resp = _client(admin, "not-a-uuid").post(
        "/api/v1/auth/login/", {"email": "admin@token.co", "password": "pass1234"}
    )

    assert resp.status_code == 200


def test_valid_token_still_resolves_the_tenant(admin):
    resp = _client(admin, str(admin.tenant_id)).get("/api/v1/billing/status/")

    assert resp.status_code == 200


def _client_without_tenant_claim(user):
    """Token bien firmado al que le falta el claim `tenant_id`. Ningún camino
    del backend lo emite así; es el caso de código que olvide ponerlo."""
    token = CustomTokenObtainPairSerializer.get_token(user).access_token
    del token["tenant_id"]
    client = APIClient(raise_request_exception=False)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.mark.parametrize("url", PROTECTED_URLS)
def test_token_without_tenant_claim_is_401(admin, url):
    """Antes pasaba con `request.tenant=None` y la vista decidía."""
    resp = _client_without_tenant_claim(admin).get(url)

    assert resp.status_code == 401
    assert resp.json() == {
        "detail": "Tu sesión no es válida. Inicia sesión de nuevo.",
        "code": "token_not_valid",
    }


def test_token_without_tenant_claim_never_lists_tenantless_users(admin, staff_without_tenant):
    resp = _client_without_tenant_claim(admin).get("/api/v1/auth/users/")

    assert resp.status_code == 401
    assert "staff@terracore.co" not in resp.content.decode()


def test_token_without_tenant_claim_on_writes_is_401(admin):
    resp = _client_without_tenant_claim(admin).post("/api/v1/sync/", {}, format="json")

    assert resp.status_code == 401


def test_public_endpoints_ignore_a_token_without_tenant_claim(admin):
    resp = _client_without_tenant_claim(admin).post(
        "/api/v1/auth/login/", {"email": "admin@token.co", "password": "pass1234"}
    )

    assert resp.status_code == 200
    assert "tenant_id" in AccessToken(resp.json()["access"])


class TestStaffWithoutTenant:
    """El staff sin tenant no tiene un JWT utilizable, así que cerrar el hueco
    no le quita nada: schema/docs/redoc los abre con la sesión de /lw-console/.
    """

    DOCS_URL = "/api/v1/schema/"

    def test_cannot_obtain_a_jwt_by_login(self, staff_without_tenant):
        resp = APIClient().post(
            "/api/v1/auth/login/", {"email": "staff@terracore.co", "password": "pass1234"}
        )

        assert resp.status_code == 400
        assert "access" not in resp.json()

    def test_a_token_without_tenant_claim_is_401_on_the_docs(self, staff_without_tenant):
        token = AccessToken.for_user(staff_without_tenant)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

        assert client.get(self.DOCS_URL).status_code == 401

    def test_the_session_flow_still_opens_the_docs(self, staff_without_tenant):
        client = Client()
        client.force_login(staff_without_tenant)

        assert client.get(self.DOCS_URL).status_code == 200

    def test_staff_with_a_tenant_still_opens_the_docs_by_jwt(self, db):
        tenant = Tenant.objects.create(name="Ops")
        staff = User.objects.create_user(
            email="ops@terracore.co", password="pass1234", tenant=tenant, is_staff=True
        )
        token = CustomTokenObtainPairSerializer.get_token(staff).access_token
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

        assert client.get(self.DOCS_URL).status_code == 200
