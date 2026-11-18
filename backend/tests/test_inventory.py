"""Inventory: write isolation, tenant-from-JWT on create, is_low_stock, low_stock filter, CRUD."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import StockMovement, Supply, Tool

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
    tenant = Tenant.objects.create(name="FarmA", plan="profesional")
    user = User.objects.create_user(
        email="admin@farma.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


@pytest.fixture
def other_tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmB", plan="profesional")
    user = User.objects.create_user(
        email="admin@farmb.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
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
        resp = _client(user_a).patch(f"{TOOLS_URL}{tool_b.pk}/", {"name": "Hacked"}, format="json")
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
        resp = _client(user).patch(f"{TOOLS_URL}{tool.pk}/", {"name": "Updated"}, format="json")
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
        supply.refresh_from_db()
        assert supply.deleted_at is not None

    def test_delete_own_tool_returns_204(self, tenant_admin):
        tenant, user = tenant_admin
        tool = Tool.objects.create(tenant=tenant, name="ToDelete")
        resp = _client(user).delete(f"{TOOLS_URL}{tool.pk}/")
        assert resp.status_code == 204
        tool.refresh_from_db()
        assert tool.deleted_at is not None


# ── is_low_stock field ─────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestIsLowStock:
    def test_true_when_quantity_below_min(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant,
            name="S1",
            category="alimento",
            quantity=3,
            min_quantity=10,
            unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL)
        assert resp.data[0]["is_low_stock"] is True

    def test_false_when_quantity_equals_min(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant,
            name="S1",
            category="alimento",
            quantity=10,
            min_quantity=10,
            unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL)
        assert resp.data[0]["is_low_stock"] is False

    def test_false_when_quantity_above_min(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant,
            name="S1",
            category="alimento",
            quantity=50,
            min_quantity=10,
            unit="kg",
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
            tenant=tenant,
            name="Low",
            category="alimento",
            quantity=2,
            min_quantity=10,
            unit="kg",
        )
        Supply.objects.create(
            tenant=tenant,
            name="OK",
            category="alimento",
            quantity=20,
            min_quantity=10,
            unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL, {"low_stock": "true"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["name"] == "Low"

    def test_without_filter_returns_all(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant,
            name="Low",
            category="alimento",
            quantity=2,
            min_quantity=10,
            unit="kg",
        )
        Supply.objects.create(
            tenant=tenant,
            name="OK",
            category="alimento",
            quantity=20,
            min_quantity=10,
            unit="kg",
        )
        resp = _client(user).get(SUPPLIES_URL)
        assert len(resp.data) == 2

    def test_low_stock_false_returns_all(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant,
            name="Low",
            category="alimento",
            quantity=2,
            min_quantity=10,
            unit="kg",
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

    def test_put_updates_supply_but_not_its_stock(self, tenant_admin):
        """`quantity` only sets the initial stock: an update that carries it is
        accepted and the field ignored, so stock never moves without a movement."""
        tenant, user = tenant_admin
        supply = Supply.objects.create(
            tenant=tenant, name="Old", category="alimento", quantity=10, unit="kg"
        )
        payload = _supply_payload(name="New", quantity="30.00")
        resp = _client(user).put(f"{SUPPLIES_URL}{supply.pk}/", payload, format="json")
        assert resp.status_code == 200
        assert resp.data["name"] == "New"
        assert resp.data["quantity"] == "10.000"
        assert not StockMovement.objects.filter(supply=supply).exists()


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
            f"{TOOLS_URL}{tool.pk}/", {"condition": "regular"}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["condition"] == "regular"


# ── Supply Stats ───────────────────────────────────────────────────────────────

STATS_URL = "/api/v1/inventory/supplies/stats/"


@pytest.mark.django_db
class TestSupplyStats:
    def test_supplies_stats_endpoint_returns_categories_and_quantities(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(
            tenant=tenant, name="S1", category="alimento", quantity=100, unit="kg"
        )
        Supply.objects.create(
            tenant=tenant, name="S2", category="medicamento", quantity=50, unit="unidad"
        )
        resp = _client(user).get(STATS_URL)
        assert resp.status_code == 200
        assert "categories" in resp.data
        assert "data" in resp.data

    def test_supplies_stats_grouped_by_category(self, tenant_admin):
        tenant, user = tenant_admin
        Supply.objects.create(tenant=tenant, name="A1", category="alimento", quantity=60, unit="kg")
        Supply.objects.create(tenant=tenant, name="A2", category="alimento", quantity=40, unit="kg")
        Supply.objects.create(
            tenant=tenant, name="M1", category="medicamento", quantity=25, unit="unidad"
        )
        resp = _client(user).get(STATS_URL)
        assert resp.status_code == 200
        idx = resp.data["categories"].index("alimento")
        assert resp.data["data"][idx] == 100.0
        idx_med = resp.data["categories"].index("medicamento")
        assert resp.data["data"][idx_med] == 25.0

    def test_supplies_stats_filtered_by_tenant(self, tenant_admin, other_tenant_admin):
        tenant_a, user_a = tenant_admin
        tenant_b, _ = other_tenant_admin
        Supply.objects.create(
            tenant=tenant_a, name="OwnSupply", category="alimento", quantity=120, unit="kg"
        )
        Supply.objects.create(
            tenant=tenant_b, name="OtherSupply", category="alimento", quantity=999, unit="kg"
        )
        resp = _client(user_a).get(STATS_URL)
        assert resp.status_code == 200
        idx = resp.data["categories"].index("alimento")
        assert resp.data["data"][idx] == 120.0


# ── StockMovement: invertir + delete role window ───────────────────────────────

MOVEMENTS_URL = "/api/v1/inventory/movements/"


def _make_supply(tenant, quantity=100):
    return Supply.objects.create(
        tenant=tenant,
        name="Insumo",
        category="alimento",
        quantity=quantity,
        unit="kg",
    )


def _make_movement(tenant, user, supply, tipo="entrada", cantidad=20):
    ant = supply.quantity
    if tipo == "entrada":
        nueva = ant + cantidad
    else:
        nueva = ant - cantidad
    supply.quantity = nueva
    supply.save(update_fields=["quantity"])
    return StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=user,
        tipo=tipo,
        cantidad=cantidad,
        cantidad_anterior=ant,
        cantidad_nueva=nueva,
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
    )


@pytest.mark.django_db
class TestStockMovementInvertir:
    def test_invertir_entrada_crea_salida_y_descuenta_stock(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=50)
        mov = _make_movement(tenant, user, supply, tipo="entrada", cantidad=20)
        supply.refresh_from_db()
        stock_antes = supply.quantity  # 70

        resp = _client(user).post(f"{MOVEMENTS_URL}{mov.pk}/reverse/")
        assert resp.status_code == 201
        assert resp.data["tipo"] == "salida"
        assert resp.data["cantidad"] == "20.000"

        supply.refresh_from_db()
        assert supply.quantity == stock_antes - 20

    def test_invertir_salida_crea_entrada_y_suma_stock(self, tenant_admin):
        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=80)
        mov = _make_movement(tenant, user, supply, tipo="salida", cantidad=15)
        supply.refresh_from_db()
        stock_antes = supply.quantity  # 65

        resp = _client(user).post(f"{MOVEMENTS_URL}{mov.pk}/reverse/")
        assert resp.status_code == 201
        assert resp.data["tipo"] == "entrada"
        assert resp.data["cantidad"] == "15.000"

        supply.refresh_from_db()
        assert supply.quantity == stock_antes + 15

    def test_invertir_entrada_con_stock_insuficiente_retorna_400(self, tenant_admin):
        """
        Si el movimiento original fue una entrada de X y el stock actual < X,
        la inversión (salida de X) dejaría stock negativo → 400.
        """
        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=5)
        # Registramos movimiento de entrada de 20 directamente (sin afectar stock de nuevo)
        mov = StockMovement.objects.create(
            tenant=tenant,
            supply=supply,
            user=user,
            tipo="entrada",
            cantidad=20,
            cantidad_anterior=0,
            cantidad_nueva=5,
            reason=StockMovement.StockReason.AJUSTE_MANUAL,
        )
        # Stock actual es 5, invertir requeriría sacar 20 → negativo
        resp = _client(user).post(f"{MOVEMENTS_URL}{mov.pk}/reverse/")
        assert resp.status_code == 400
        assert "Stock insuficiente" in resp.data["detail"]

    def test_invertir_otro_tenant_retorna_404(self, tenant_admin, other_tenant_admin):
        tenant_b, user_b = other_tenant_admin
        supply_b = _make_supply(tenant_b, quantity=50)
        mov_b = _make_movement(tenant_b, user_b, supply_b, tipo="entrada", cantidad=10)

        _, user_a = tenant_admin
        resp = _client(user_a).post(f"{MOVEMENTS_URL}{mov_b.pk}/reverse/")
        assert resp.status_code == 404


@pytest.mark.django_db
class TestStockMovementDeleteRoleWindow:
    def test_admin_puede_borrar_movimiento_viejo(self, tenant_admin):
        from datetime import timedelta

        from django.utils import timezone

        tenant, user = tenant_admin
        supply = _make_supply(tenant, quantity=50)
        mov = _make_movement(tenant, user, supply, tipo="entrada", cantidad=10)
        StockMovement.objects.filter(pk=mov.pk).update(
            created_at=timezone.now() - timedelta(minutes=30)
        )
        resp = _client(user).delete(f"{MOVEMENTS_URL}{mov.pk}/")
        assert resp.status_code == 204

    def test_operador_puede_borrar_movimiento_reciente(self, tenant_admin):
        tenant, _ = tenant_admin
        operator = User.objects.create_user(
            email="op_del@test.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
        supply = _make_supply(tenant, quantity=50)
        mov = _make_movement(tenant, operator, supply, tipo="entrada", cantidad=10)
        resp = _client(operator).delete(f"{MOVEMENTS_URL}{mov.pk}/")
        assert resp.status_code == 204

    def test_operador_no_puede_borrar_movimiento_mayor_10min(self, tenant_admin):
        from datetime import timedelta

        from django.utils import timezone

        tenant, admin_user = tenant_admin
        operator = User.objects.create_user(
            email="op_del2@test.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
        supply = _make_supply(tenant, quantity=50)
        mov = _make_movement(tenant, operator, supply, tipo="entrada", cantidad=10)
        StockMovement.objects.filter(pk=mov.pk).update(
            created_at=timezone.now() - timedelta(minutes=11)
        )
        resp = _client(operator).delete(f"{MOVEMENTS_URL}{mov.pk}/")
        assert resp.status_code == 403
        assert "Ventana de edición cerrada" in str(resp.data)


# ── Roles: only an admin deletes supplies and tools ──────────────────────────────


@pytest.fixture
def operator_user(tenant_admin):
    tenant, _ = tenant_admin
    return User.objects.create_user(
        email="op_roles@farma.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )


@pytest.mark.django_db
class TestOperatorCannotDelete:
    def test_operator_creates_and_edits_a_supply_but_cannot_delete_it(self, operator_user):
        client = _client(operator_user)
        created = client.post(SUPPLIES_URL, _supply_payload(), format="json")
        assert created.status_code == 201
        url = f"{SUPPLIES_URL}{created.data['id']}/"
        assert client.patch(url, {"name": "Pasto seco"}, format="json").status_code == 200

        assert client.delete(url).status_code == 403
        assert Supply.objects.get(pk=created.data["id"]).deleted_at is None

    def test_operator_creates_and_edits_a_tool_but_cannot_delete_it(self, operator_user):
        client = _client(operator_user)
        created = client.post(TOOLS_URL, _tool_payload(), format="json")
        assert created.status_code == 201
        url = f"{TOOLS_URL}{created.data['id']}/"
        assert client.patch(url, {"name": "Pala ancha"}, format="json").status_code == 200

        assert client.delete(url).status_code == 403
        assert Tool.objects.get(pk=created.data["id"]).deleted_at is None


# ── Tool code: unique among the live tools of a tenant ───────────────────────────

DUPLICATE_TOOL_CODE = "Ya existe una herramienta con este código."


@pytest.mark.django_db
class TestToolCodeUnique:
    def test_manual_create_with_a_taken_code_is_refused(self, tenant_admin):
        _, user = tenant_admin
        client = _client(user)
        assert (
            client.post(TOOLS_URL, _tool_payload(code="HER-001"), format="json").status_code == 201
        )

        resp = client.post(
            TOOLS_URL, _tool_payload(code="HER-001", name="Rastrillo"), format="json"
        )

        assert resp.status_code == 400
        assert resp.data["errors"]["code"] == [DUPLICATE_TOOL_CODE]

    def test_edit_to_a_taken_code_is_refused_and_keeping_its_own_is_not(self, tenant_admin):
        _, user = tenant_admin
        client = _client(user)
        client.post(TOOLS_URL, _tool_payload(code="HER-001"), format="json")
        other = client.post(TOOLS_URL, _tool_payload(code="HER-002", name="Pica"), format="json")
        url = f"{TOOLS_URL}{other.data['id']}/"

        assert (
            client.patch(url, {"code": "HER-002", "name": "Pica 2"}, format="json").status_code
            == 200
        )
        resp = client.patch(url, {"code": "HER-001"}, format="json")
        assert resp.status_code == 400
        assert resp.data["errors"]["code"] == [DUPLICATE_TOOL_CODE]

    def test_a_deleted_tool_frees_its_code_and_blank_codes_never_collide(self, tenant_admin):
        _, user = tenant_admin
        client = _client(user)
        first = client.post(TOOLS_URL, _tool_payload(code="HER-001"), format="json")
        client.delete(f"{TOOLS_URL}{first.data['id']}/")

        assert (
            client.post(TOOLS_URL, _tool_payload(code="HER-001"), format="json").status_code == 201
        )
        assert (
            client.post(TOOLS_URL, _tool_payload(name="Sin código 1"), format="json").status_code
            == 201
        )
        assert (
            client.post(TOOLS_URL, _tool_payload(name="Sin código 2"), format="json").status_code
            == 201
        )

    def test_another_tenant_can_use_the_same_code(self, tenant_admin, other_tenant_admin):
        _, user_a = tenant_admin
        _, user_b = other_tenant_admin
        assert (
            _client(user_a)
            .post(TOOLS_URL, _tool_payload(code="HER-001"), format="json")
            .status_code
            == 201
        )
        assert (
            _client(user_b)
            .post(TOOLS_URL, _tool_payload(code="HER-001"), format="json")
            .status_code
            == 201
        )

    def test_the_database_refuses_a_duplicate_live_code(self, tenant_admin):
        from django.db import IntegrityError, transaction

        tenant, _ = tenant_admin
        Tool.objects.create(tenant=tenant, name="Pala", code="HER-001")
        with pytest.raises(IntegrityError), transaction.atomic():
            Tool.objects.create(tenant=tenant, name="Pica", code="HER-001")

    def test_import_reports_a_code_already_taken(self, tenant_admin):
        tenant, user = tenant_admin
        Tool.objects.create(tenant=tenant, name="Pala", code="HER-001")

        resp = _client(user).post(
            f"{TOOLS_URL}import/",
            {
                "records": [
                    _tool_payload(code="HER-001", name="Pica", last_maintenance="2026-01-01")
                ]
            },
            format="json",
        )

        assert resp.status_code == 400
        assert resp.data["errors"][0]["detail"] == DUPLICATE_TOOL_CODE


@pytest.mark.django_db
class TestToolNotesLimit:
    def test_notes_over_500_characters_are_refused(self, tenant_admin):
        _, user = tenant_admin
        client = _client(user)
        assert (
            client.post(TOOLS_URL, _tool_payload(notes="x" * 500), format="json").status_code == 201
        )

        resp = client.post(TOOLS_URL, _tool_payload(name="Pica", notes="x" * 501), format="json")

        assert resp.status_code == 400
        assert "notes" in resp.data["errors"]
