"""Supply-specific tests: new fields, extended filters, bulk-delete, decrease-stock."""

import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Supply
from notifications.models import Notification
from rest_framework.test import APIClient

SUPPLIES_URL = "/api/v1/inventory/supplies/"
BULK_DELETE_URL = f"{SUPPLIES_URL}bulk-delete/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmX")
    user = User.objects.create_user(
        email="admin@farmx.com", password="pass1234",
        tenant=tenant, role=User.Role.ADMIN,
    )
    return tenant, user


def _make_supply(tenant, **kwargs):
    defaults = dict(name="Pasto", category="alimento", quantity=100, min_quantity=20, unit="kg")
    defaults.update(kwargs)
    return Supply.objects.create(tenant=tenant, **defaults)


# ── Create with all fields ─────────────────────────────────────────────────────


@pytest.mark.django_db
class TestCreateSupply:
    def test_create_supply_all_fields(self, tenant_admin):
        _, user = tenant_admin
        payload = {
            "name": "Concentrado Lechero",
            "category": "alimento",
            "quantity": "340.00",
            "min_quantity": "200.00",
            "unit": "kg",
            "supplier": "Agroveterinaria Urabá",
            "last_purchase": "2026-05-20",
            "unit_cost": "45000.00",
            "nota": "Proveedor confiable",
        }
        resp = _client(user).post(SUPPLIES_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["unit_cost"] == "45000.00"
        assert resp.data["nota"] == "Proveedor confiable"
        assert resp.data["last_purchase"] == "2026-05-20"

    def test_create_negative_quantity_returns_400(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(
            SUPPLIES_URL,
            {"name": "X", "category": "alimento", "quantity": "-1", "unit": "kg"},
            format="json",
        )
        assert resp.status_code == 400

    def test_create_negative_unit_cost_returns_400(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(
            SUPPLIES_URL,
            {"name": "X", "category": "alimento", "quantity": "10", "unit": "kg", "unit_cost": "-5"},
            format="json",
        )
        assert resp.status_code == 400


# ── Filters ───────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSupplyFilters:
    def test_filter_by_nombre(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Concentrado Bovino")
        _make_supply(tenant, name="Pasto Kikuyo")
        resp = _client(user).get(SUPPLIES_URL, {"nombre": "Concentrado"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Concentrado Bovino"

    def test_filter_by_categoria(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="A", category="alimento")
        _make_supply(tenant, name="B", category="medicamento")
        resp = _client(user).get(SUPPLIES_URL, {"categoria": "alimento"})
        assert resp.status_code == 200
        assert all(s["category"] == "alimento" for s in resp.data)
        assert len(resp.data) == 1

    def test_filter_by_estado_ok(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="OK", quantity=100, min_quantity=20)
        _make_supply(tenant, name="Bajo", quantity=10, min_quantity=20)
        resp = _client(user).get(SUPPLIES_URL, {"estado": "ok"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "OK"

    def test_filter_by_estado_bajo(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Bajo", quantity=10, min_quantity=20)
        _make_supply(tenant, name="OK", quantity=100, min_quantity=20)
        _make_supply(tenant, name="Critico", quantity=0, min_quantity=20)
        resp = _client(user).get(SUPPLIES_URL, {"estado": "bajo"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Bajo"

    def test_filter_by_estado_critico(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Critico", quantity=0, min_quantity=20)
        _make_supply(tenant, name="OK", quantity=100, min_quantity=20)
        resp = _client(user).get(SUPPLIES_URL, {"estado": "critico"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Critico"

    def test_filter_by_price_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Cheap", unit_cost=1000)
        _make_supply(tenant, name="Expensive", unit_cost=50000)
        resp = _client(user).get(SUPPLIES_URL, {"costo_min": "2000", "costo_max": "60000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Expensive"

    def test_filter_by_date_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Recent", last_purchase="2026-05-01")
        _make_supply(tenant, name="Old", last_purchase="2025-01-01")
        resp = _client(user).get(SUPPLIES_URL, {
            "ultima_compra_after": "2026-01-01",
            "ultima_compra_before": "2026-12-31",
        })
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Recent"

    def test_filter_by_proveedor(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="A", supplier="Agroveterinaria Urabá")
        _make_supply(tenant, name="B", supplier="Otro Proveedor")
        resp = _client(user).get(SUPPLIES_URL, {"proveedor": "Agroveter"})
        assert resp.status_code == 200
        assert len(resp.data) == 1

    def test_filter_by_cantidad_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_supply(tenant, name="Small", quantity=5)
        _make_supply(tenant, name="Big", quantity=500)
        resp = _client(user).get(SUPPLIES_URL, {"cantidad_min": "100", "cantidad_max": "600"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Big"


# ── Bulk delete ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestBulkDelete:
    def test_bulk_delete_success(self, tenant_admin):
        tenant, user = tenant_admin
        s1 = _make_supply(tenant, name="S1")
        s2 = _make_supply(tenant, name="S2")
        s3 = _make_supply(tenant, name="S3")
        ids = [str(s1.pk), str(s2.pk), str(s3.pk)]
        resp = _client(user).post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 3
        assert not Supply.objects.filter(pk__in=ids).exists()

    def test_bulk_delete_atomic_rejects_all_on_invalid_id(self, tenant_admin):
        tenant, user = tenant_admin
        s1 = _make_supply(tenant, name="S1")
        s2 = _make_supply(tenant, name="S2")
        fake_id = "00000000-0000-0000-0000-000000000000"
        ids = [str(s1.pk), str(s2.pk), fake_id]
        resp = _client(user).post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.status_code == 400
        assert Supply.objects.filter(pk__in=[s1.pk, s2.pk]).count() == 2

    def test_bulk_delete_empty_ids_returns_400(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(BULK_DELETE_URL, {"ids": []}, format="json")
        assert resp.status_code == 400

    def test_bulk_delete_other_tenant_supply_returns_400(self, tenant_admin, db):
        tenant_a, user_a = tenant_admin
        tenant_b = Tenant.objects.create(name="FarmB2")
        supply_b = _make_supply(tenant_b, name="BSupply")
        resp = _client(user_a).post(
            BULK_DELETE_URL, {"ids": [str(supply_b.pk)]}, format="json"
        )
        assert resp.status_code == 400
        assert Supply.objects.filter(pk=supply_b.pk).exists()


# ── Decrease stock ────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestDecreaseStock:
    def test_decrease_stock_success(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="Vacuna", quantity=340, min_quantity=50)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 10, "reason": "vacuna_registrada"}, format="json")
        assert resp.status_code == 200
        assert resp.data["cantidad_anterior"] == 340.0
        assert resp.data["cantidad_nueva"] == 330.0
        assert resp.data["quantity_decreased"] == 10.0
        supply.refresh_from_db()
        assert float(supply.quantity) == 330.0

    def test_decrease_stock_insufficient_returns_400(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="Escaso", quantity=5, min_quantity=10)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 10, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 400
        supply.refresh_from_db()
        assert float(supply.quantity) == 5.0

    def test_decrease_stock_invalid_reason_returns_400(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=100)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 5, "reason": "razon_invalida"}, format="json")
        assert resp.status_code == 400

    def test_decrease_stock_zero_quantity_returns_400(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=100)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 0, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 400

    def test_decrease_stock_creates_notification_when_low(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="BajoSupply", quantity=30, min_quantity=25)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 10, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 200
        # quantity now 20 <= min_quantity 25 → notification created
        assert Notification.objects.filter(
            tenant=tenant,
            type=Notification.Type.STOCK_LOW,
        ).exists()

    def test_decrease_stock_no_notification_when_still_ok(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, name="OKSupply", quantity=200, min_quantity=20)
        url = f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"
        resp = _client(user).post(url, {"quantity": 10, "reason": "ajuste_manual"}, format="json")
        assert resp.status_code == 200
        assert not Notification.objects.filter(
            tenant=tenant,
            type=Notification.Type.STOCK_LOW,
        ).exists()
