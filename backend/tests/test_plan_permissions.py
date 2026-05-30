"""Plan-based permission tests: tools (profesional+) and finance (enterprise only)."""

import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Tool
from rest_framework.test import APIClient

TOOLS_URL = "/api/v1/inventario/herramientas/"
FINANCE_URL = "/api/v1/finanzas/resumen/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _make_user(plan, role=User.Role.ADMIN):
    tenant = Tenant.objects.create(name=f"Farm-{plan}")
    return User.objects.create_user(
        email=f"{plan}@test.com",
        password="pass1234",
        tenant=tenant,
        role=role,
        plan=plan,
    )


@pytest.fixture
def user_semilla(db):
    return _make_user(User.Plan.SEMILLA)


@pytest.fixture
def user_profesional(db):
    return _make_user(User.Plan.PROFESIONAL)


@pytest.fixture
def user_enterprise(db):
    return _make_user(User.Plan.ENTERPRISE)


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
    errors = response.data.get("errors", {})
    assert "upgrade_url" in errors
    assert "terracoreapp.co" in errors["upgrade_url"][0]
    assert errors["current_plan"][0] == User.Plan.SEMILLA
    assert errors["required_plan"][0] == "profesional"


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


# --- Finance: blocked for semilla and profesional ---

def test_semilla_cannot_access_finance(user_semilla):
    response = _client(user_semilla).get(FINANCE_URL)
    assert response.status_code == 403


def test_profesional_cannot_access_finance(user_profesional):
    response = _client(user_profesional).get(FINANCE_URL)
    assert response.status_code == 403


def test_profesional_finance_error_includes_upgrade_url(user_profesional):
    response = _client(user_profesional).get(FINANCE_URL)
    assert response.status_code == 403
    errors = response.data.get("errors", {})
    assert "upgrade_url" in errors
    assert errors["current_plan"][0] == User.Plan.PROFESIONAL
    assert errors["required_plan"][0] == "enterprise"


# --- Finance: allowed for enterprise ---

def test_enterprise_can_access_finance(user_enterprise):
    response = _client(user_enterprise).get(FINANCE_URL)
    assert response.status_code == 200


# --- Cross-tenant isolation ---

def test_cross_tenant_tools_isolation(db):
    tenant_a = Tenant.objects.create(name="Farm A")
    tenant_b = Tenant.objects.create(name="Farm B")

    user_a = User.objects.create_user(
        email="a@pro.com", password="pass1234",
        tenant=tenant_a, role=User.Role.ADMIN, plan=User.Plan.PROFESIONAL,
    )
    user_b = User.objects.create_user(
        email="b@pro.com", password="pass1234",
        tenant=tenant_b, role=User.Role.ADMIN, plan=User.Plan.PROFESIONAL,
    )
    Tool.objects.create(tenant=tenant_a, name="Machete A")

    response = _client(user_b).get(TOOLS_URL)
    assert response.status_code == 200
    data = response.data
    items = data.get("results", data) if isinstance(data, dict) else data
    names = [t["name"] for t in items]
    assert "Machete A" not in names
