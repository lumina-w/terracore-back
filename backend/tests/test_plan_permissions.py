"""Plan-based permission tests: tools (profesional+) and finance (enterprise only)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Tool

TOOLS_URL = "/api/v1/inventory/tools/"
FINANCE_URL = "/api/v1/finance/summary/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _make_user(plan, role=User.Role.ADMIN, trial=False):
    # El plan vive solo en `Tenant.plan`. Un trial no es un plan: es un tenant
    # con `trial_ends_at` en el futuro, y se gatea por el plan que está probando.
    tenant = Tenant.objects.create(
        name=f"Farm-{plan}",
        plan=plan,
        trial_ends_at=timezone.now() + timedelta(days=14) if trial else None,
    )
    return User.objects.create_user(
        email=f"{plan}@test.com",
        password="pass1234",
        tenant=tenant,
        role=role,
    )


@pytest.fixture
def user_semilla(db):
    return _make_user(Tenant.Plan.SEMILLA)


@pytest.fixture
def user_profesional(db):
    return _make_user(Tenant.Plan.PROFESIONAL)


@pytest.fixture
def user_enterprise(db):
    return _make_user(Tenant.Plan.ENTERPRISE)


# --- Tools: blocked for semilla ---


def test_semilla_cannot_list_tools(user_semilla):
    response = _client(user_semilla).get(TOOLS_URL)
    assert response.status_code == 403


def test_semilla_cannot_create_tool(user_semilla):
    response = _client(user_semilla).post(TOOLS_URL, {"name": "Pala"}, format="json")
    assert response.status_code == 403


def test_semilla_error_includes_upgrade_url(user_semilla):
    response = _client(user_semilla).get(TOOLS_URL)
    assert response.status_code == 403
    # El motivo va en `detail` y el contexto al mismo nivel (docs/API.md, Caso 4).
    assert response.data["detail"] == "Módulo no disponible en tu plan"
    assert "errors" not in response.data
    assert "terracoreapp.co" in response.data["upgrade_url"]
    assert response.data["current_plan"] == Tenant.Plan.SEMILLA
    assert response.data["required_plan"] == "profesional"


# --- Tools: allowed for profesional ---


def test_profesional_can_list_tools(user_profesional):
    response = _client(user_profesional).get(TOOLS_URL)
    assert response.status_code == 200


def test_profesional_can_create_tool(user_profesional):
    response = _client(user_profesional).post(TOOLS_URL, {"name": "Pala"}, format="json")
    assert response.status_code in (200, 201)


# --- Tools: allowed for enterprise ---


def test_enterprise_can_list_tools(user_enterprise):
    response = _client(user_enterprise).get(TOOLS_URL)
    assert response.status_code == 200


# --- Tools import: respeta el gate de plan (regresión: el @action dropeaba IsProfessionalOrEnterprise) ---

TOOLS_IMPORT_URL = f"{TOOLS_URL}import/"


def test_semilla_cannot_import_tools(user_semilla):
    response = _client(user_semilla).post(
        TOOLS_IMPORT_URL, {"records": [{"name": "Pala"}]}, format="json"
    )
    assert response.status_code == 403


def test_semilla_trial_cannot_import_tools(db):
    user = _make_user(Tenant.Plan.SEMILLA, trial=True)
    response = _client(user).post(TOOLS_IMPORT_URL, {"records": [{"name": "Pala"}]}, format="json")
    assert response.status_code == 403


def test_profesional_can_import_tools(user_profesional):
    response = _client(user_profesional).post(
        TOOLS_IMPORT_URL, {"records": [{"name": "Pala"}]}, format="json"
    )
    assert response.status_code in (200, 201)


def test_enterprise_can_import_tools(user_enterprise):
    response = _client(user_enterprise).post(
        TOOLS_IMPORT_URL, {"records": [{"name": "Martillo"}]}, format="json"
    )
    assert response.status_code in (200, 201)


# --- Finance: available in the 3 plans (vendida desde 16-jul-2026) ---


def test_semilla_can_access_finance(user_semilla):
    response = _client(user_semilla).get(FINANCE_URL)
    assert response.status_code == 200


def test_profesional_can_access_finance(user_profesional):
    response = _client(user_profesional).get(FINANCE_URL)
    assert response.status_code == 200


def test_semilla_trial_can_access_finance(db):
    user = _make_user(Tenant.Plan.SEMILLA, trial=True)
    response = _client(user).get(FINANCE_URL)
    assert response.status_code == 200


def test_enterprise_can_access_finance(user_enterprise):
    response = _client(user_enterprise).get(FINANCE_URL)
    assert response.status_code == 200


# --- Cross-tenant isolation ---


def test_cross_tenant_tools_isolation(db):
    tenant_a = Tenant.objects.create(name="Farm A", plan="profesional")
    tenant_b = Tenant.objects.create(name="Farm B", plan="profesional")

    User.objects.create_user(
        email="a@pro.com",
        password="pass1234",
        tenant=tenant_a,
        role=User.Role.ADMIN,
    )
    user_b = User.objects.create_user(
        email="b@pro.com",
        password="pass1234",
        tenant=tenant_b,
        role=User.Role.ADMIN,
    )
    Tool.objects.create(tenant=tenant_a, name="Machete A")

    response = _client(user_b).get(TOOLS_URL)
    assert response.status_code == 200
    data = response.data
    items = data.get("results", data) if isinstance(data, dict) else data
    names = [t["name"] for t in items]
    assert "Machete A" not in names
