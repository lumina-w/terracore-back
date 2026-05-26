"""Inventory: write isolation, tenant-from-JWT on create, is_low_stock, low_stock filter, CRUD."""

import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Supply, Tool
from rest_framework.test import APIClient

SUPPLIES_URL = "/api/v1/inventory/supplies/"
TOOLS_URL = "/api/v1/inventory/tools/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _supply_payload(**overrides):
    payload = {"name": "Pasto", "category": "alimento", "quantity": "20.00", "unit": "kg"}
    payload.update(overrides)
    return payload


def _tool_payload(**overrides):
    payload = {"name": "Pala"}
    payload.update(overrides)
    return payload


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmA")
    user = User.objects.create_user(
        email="admin@farma.com", password="pass1234",
        tenant=tenant, role=User.Role.ADMIN, plan=User.Plan.PROFESIONAL,
    )
    return tenant, user


@pytest.fixture
def other_tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmB")
    user = User.objects.create_user(
        email="admin@farmb.com", password="pass1234",
        tenant=tenant, role=User.Role.ADMIN, plan=User.Plan.PROFESIONAL,
    )
    return tenant, user


@pytest.fixture
def supply_b(other_tenant_admin):
    tenant, _ = other_tenant_admin
    return Supply.objects.create(
        tenant=tenant, name="SupB", category="alimento", quantity=10, unit="kg"
    )


@pytest.fixture
def tool_b(other_tenant_admin):
    tenant, _ = other_tenant_admin
    return Tool.objects.create(tenant=tenant, name="ToolB")


# ── Authentication ─────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAuthentication:
    def test_supply_post_unauthenticated_returns_401(self):
        assert APIClient().post(SUPPLIES_URL, _supply_payload()).status_code == 401

    def test_tool_post_unauthenticated_returns_401(self):
        assert APIClient().post(TOOLS_URL, _tool_payload()).status_code == 401


# ── Tenant from JWT on create ──────────────────────────────────────────────────


@pytest.mark.django_db
class TestTenantAssignedFromJWT:
    def test_supply_tenant_set_from_jwt_not_body(self, tenant_admin):
        tenant, user = tenant_admin
        resp = _client(user).post(SUPPLIES_URL, _supply_payload(), format="json")
        assert resp.status_code == 201
        supply = Supply.objects.get(pk=resp.data["id"])
        assert supply.tenant_id == tenant.id

    def test_tool_tenant_set_from_jwt_not_body(self, tenant_admin):
        tenant, user = tenant_admin
        resp = _client(user).post(TOOLS_URL, _tool_payload(), format="json")
        assert resp.status_code == 201
        tool = Tool.objects.get(pk=resp.data["id"])
        assert tool.tenant_id == tenant.id


# ── Write isolation: PATCH ─────────────────────────────────────────────────────


@pytest.mark.django_db
class TestWriteIsolationPatch:
    def test_patch_other_tenant_supply_returns_404(self, tenant_admin, supply_b):
        _, user_a = tenant_admin
        resp = _client(user_a).patch(
            f"{SUPPLIES_URL}{supply_b.pk}/", {"name": "Hacked"}, format="json"
        )
        assert resp.status_code == 404

    def test_patch_other_tenant_tool_returns_404(self, tenant_admin, tool_b):
        _, user_a = tenant_admin
        resp = _client(user_a).patch(
            f"{TOOLS_URL}{tool_b.pk}/", {"name": "Hacked"}, format="json"
        )
        assert resp.status_code == 404

    def test_patch_own_supply_succeeds(self, tenant_admin):
        tenant, user = tenant_admin
        supply = Supply.objects.create(
            tenant=tenant, name="Original", category="alimento", quantity=10, unit="kg"
        )
        resp = _client(user).patch(
            f"{SUPPLIES_URL}{supply.pk}/", {"name": "Updated"}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["name"] == "Updated"

    def test_patch_own_tool_succeeds(self, tenant_admin):
        tenant, user = tenant_admin
        tool = Tool.objects.create(tenant=tenant, name="Original")
        resp = _client(user).patch(
            f"{TOOLS_URL}{tool.pk}/", {"name": "Updated"}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["name"] == "Updated"


# ── Write isolation: DELETE ────────────────────────────────────────────────────


@pytest.mark.django_db
class TestWriteIsolationDelete:
    def test_delete_other_tenant_supply_returns_404(self, tenant_admin, supply_b):
        _, user_a = tenant_admin
        resp = _client(user_a).delete(f"{SUPPLIES_URL}{supply_b.pk}/")
        assert resp.status_code == 404
        assert Supply.objects.filter(pk=supply_b.pk).exists()

    def test_delete_other_tenant_tool_returns_404(self, tenant_admin, tool_b):
        _, user_a = tenant_admin
        resp = _client(user_a).delete(f"{TOOLS_URL}{tool_b.pk}/")
        assert resp.status_code == 404
        assert Tool.objects.filter(pk=tool_b.pk).exists()

    def test_delete_own_supply_returns_204(self, tenant_admin):
        tenant, user = tenant_admin
        supply = Supply.objects.create(
            tenant=tenant, name="ToDelete", category="alimento", quantity=5, unit="kg"
        )
        resp = _client(user).delete(f"{SUPPLIES_URL}{supply.pk}/")
        assert resp.status_code == 204
        assert not Supply.objects.filter(pk=supply.pk).exists()

    def test_delete_own_tool_returns_204(self, tenant_admin):
        tenant, user = tenant_admin
        tool = Tool.objects.create(tenant=tenant, name="ToDelete")
        resp = _client(user).delete(f"{TOOLS_URL}{tool.pk}/")
        assert resp.status_code == 204
        assert not Tool.objects.filter(pk=tool.pk).exists()


# ── is_low_stock field ─────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestIsLowStock:
    def test_true_when_quantity_below_min(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant, name="S1", category="alimento",
            quantity=3, min_quantity=10, unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL)
        assert resp.data[0]["is_low_stock"] is True

    def test_false_when_quantity_equals_min(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant, name="S1", category="alimento",
            quantity=10, min_quantity=10, unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL)
        assert resp.data[0]["is_low_stock"] is False

    def test_false_when_quantity_above_min(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant, name="S1", category="alimento",
            quantity=50, min_quantity=10, unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL)
        assert resp.data[0]["is_low_stock"] is False

    def test_present_in_create_response(self, tenant_admin):
        _, user = tenant_admin
        payload = _supply_payload(quantity="5.00", min_quantity="10.00")
        resp = _client(user).post(SUPPLIES_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["is_low_stock"] is True


# ── low_stock filter ───────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestLowStockFilter:
    def test_low_stock_true_returns_only_low_supplies(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant, name="Low", category="alimento",
            quantity=2, min_quantity=10, unit="kg",
        )
        Supply.objects.create(
            tenant=tenant, name="OK", category="alimento",
            quantity=20, min_quantity=10, unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL, {"low_stock": "true"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Low"

    def test_without_filter_returns_all(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant, name="Low", category="alimento",
            quantity=2, min_quantity=10, unit="kg",
        )
        Supply.objects.create(
            tenant=tenant, name="OK", category="alimento",
            quantity=20, min_quantity=10, unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL)
        assert len(resp.data) == 2

    def test_low_stock_false_returns_all(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant, name="Low", category="alimento",
            quantity=2, min_quantity=10, unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL, {"low_stock": "false"})
        assert len(resp.data) == 1


# ── Supply CRUD ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSupplyCRUD:
    def test_create_returns_201(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(SUPPLIES_URL, _supply_payload(), format="json")
        assert resp.status_code == 201
        assert "id" in resp.data

    def test_list_returns_200(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).get(SUPPLIES_URL)
        assert resp.status_code == 200

    def test_retrieve_returns_200(self, tenant_admin):
        tenant, user = tenant_admin
        supply = Supply.objects.create(
            tenant=tenant, name="S1", category="alimento", quantity=10, unit="kg"
        )
        resp = _client(user).get(f"{SUPPLIES_URL}{supply.pk}/")
        assert resp.status_code == 200

    def test_put_updates_supply(self, tenant_admin):
        tenant, user = tenant_admin
        supply = Supply.objects.create(
            tenant=tenant, name="Old", category="alimento", quantity=10, unit="kg"
        )
        payload = _supply_payload(name="New", quantity="30.00")
        resp = _client(user).put(f"{SUPPLIES_URL}{supply.pk}/", payload, format="json")
        assert resp.status_code == 200
        assert resp.data["name"] == "New"
        assert resp.data["quantity"] == "30.00"


# ── Tool CRUD ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestToolCRUD:
    def test_create_returns_201(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(TOOLS_URL, _tool_payload(), format="json")
        assert resp.status_code == 201
        assert "id" in resp.data

    def test_list_returns_200(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).get(TOOLS_URL)
        assert resp.status_code == 200

    def test_retrieve_returns_200(self, tenant_admin):
        tenant, user = tenant_admin
        tool = Tool.objects.create(tenant=tenant, name="T1")
        resp = _client(user).get(f"{TOOLS_URL}{tool.pk}/")
        assert resp.status_code == 200

    def test_patch_condition(self, tenant_admin):
        tenant, user = tenant_admin
        tool = Tool.objects.create(tenant=tenant, name="T1")
        resp = _client(user).patch(
            f"{TOOLS_URL}{tool.pk}/", {"condition": "malo"}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["condition"] == "malo"


# ── Supply Stats ───────────────────────────────────────────────────────────────

STATS_URL = "/api/v1/inventory/supplies/stats/"


@pytest.mark.django_db
class TestSupplyStats:
    def test_supplies_stats_endpoint_returns_categories_and_quantities(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(tenant=tenant, name="S1", category="alimento", quantity=100, unit="kg")
        Supply.objects.create(tenant=tenant, name="S2", category="medicamento", quantity=50, unit="unidad")
        resp = _client(user).get(STATS_URL)
        assert resp.status_code == 200
        assert "categories" in resp.data
        assert "data" in resp.data

    def test_supplies_stats_grouped_by_category(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(tenant=tenant, name="A1", category="alimento", quantity=60, unit="kg")
        Supply.objects.create(tenant=tenant, name="A2", category="alimento", quantity=40, unit="kg")
        Supply.objects.create(tenant=tenant, name="M1", category="medicamento", quantity=25, unit="unidad")
        resp = _client(user).get(STATS_URL)
        assert resp.status_code == 200
        idx = resp.data["categories"].index("alimento")
        assert resp.data["data"][idx] == 100.0
        idx_med = resp.data["categories"].index("medicamento")
        assert resp.data["data"][idx_med] == 25.0

    def test_supplies_stats_filtered_by_tenant(self, tenant_admin, other_tenant_admin):
        tenant_a, user_a = tenant_admin
        tenant_b, _ = other_tenant_admin
        Supply.objects.create(tenant=tenant_a, name="OwnSupply", category="alimento", quantity=120, unit="kg")
        Supply.objects.create(tenant=tenant_b, name="OtherSupply", category="alimento", quantity=999, unit="kg")
        resp = _client(user_a).get(STATS_URL)
        assert resp.status_code == 200
        idx = resp.data["categories"].index("alimento")
        assert resp.data["data"][idx] == 120.0
