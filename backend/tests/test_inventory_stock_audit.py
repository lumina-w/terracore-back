"""Inventory: tool costs over REST, stock that only moves through a movement,
the cross-supply movement list, and the facility cut on bulk-delete and stats."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch as mock_patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from inventory.models import StockMovement, Supply, Tool

SUPPLIES_URL = "/api/v1/inventory/supplies/"
TOOLS_URL = "/api/v1/inventory/tools/"
MOVEMENTS_URL = "/api/v1/inventory/movements/"
STATS_URL = "/api/v1/inventory/supplies/stats/"
BULK_DELETE_URL = f"{SUPPLIES_URL}bulk-delete/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return c


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="Finca Stock", plan="profesional")
    admin = User.objects.create_user(
        email="admin@stock.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    operator = User.objects.create_user(
        email="op@stock.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    other_operator = User.objects.create_user(
        email="op2@stock.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    return {"tenant": tenant, "admin": admin, "operator": operator, "other": other_operator}


def _supply(tenant, **kwargs):
    defaults = dict(name="Sal", category="suplementos", quantity=100, min_quantity=10, unit="kg")
    defaults.update(kwargs)
    return Supply.objects.create(tenant=tenant, **defaults)


def _movement(tenant, supply, user, tipo="entrada", cantidad=5):
    before = supply.quantity
    after = before + cantidad if tipo == "entrada" else before - cantidad
    supply.quantity = after
    supply.save(update_fields=["quantity"])
    return StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=user,
        tipo=tipo,
        cantidad=cantidad,
        cantidad_anterior=before,
        cantidad_nueva=after,
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
    )


# ── Tool costs ─────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestToolCosts:
    def test_create_persists_and_returns_both_costs(self, farm):
        resp = _client(farm["admin"]).post(
            TOOLS_URL,
            {"name": "Guadaña", "purchase_cost": "350000.00", "maintenance_cost": "45000.50"},
            format="json",
        )
        assert resp.status_code == 201
        assert resp.data["purchase_cost"] == "350000.00"
        assert resp.data["maintenance_cost"] == "45000.50"
        tool = Tool.objects.get(pk=resp.data["id"])
        assert tool.purchase_cost == Decimal("350000.00")
        assert tool.maintenance_cost == Decimal("45000.50")

    def test_patch_updates_costs_and_list_returns_them(self, farm):
        tool = Tool.objects.create(tenant=farm["tenant"], name="Pala", purchase_cost=10)
        resp = _client(farm["admin"]).patch(
            f"{TOOLS_URL}{tool.pk}/", {"maintenance_cost": "1200.00"}, format="json"
        )
        assert resp.status_code == 200
        tool.refresh_from_db()
        assert tool.maintenance_cost == Decimal("1200.00")
        # A PATCH that does not mention a cost leaves it alone.
        assert tool.purchase_cost == Decimal("10.00")

        listed = _rows(_client(farm["admin"]).get(TOOLS_URL).data)
        assert listed[0]["purchase_cost"] == "10.00"
        assert listed[0]["maintenance_cost"] == "1200.00"

    @pytest.mark.parametrize("field", ["purchase_cost", "maintenance_cost"])
    def test_negative_cost_is_rejected(self, farm, field):
        resp = _client(farm["admin"]).post(TOOLS_URL, {"name": "Pala", field: "-1"}, format="json")
        assert resp.status_code == 400
        assert field in resp.data["errors"]


# ── Stock only moves through a movement ───────────────────────────────────────


@pytest.mark.django_db
class TestSupplyQuantityIsAudited:
    def test_create_with_quantity_records_the_initial_stock_in_one_request(self, farm):
        resp = _client(farm["admin"]).post(
            SUPPLIES_URL,
            {"name": "Urea", "category": "fertilizante", "quantity": "40", "unit": "kg"},
            format="json",
        )
        assert resp.status_code == 201
        assert resp.data["quantity"] == "40.00"
        movement = StockMovement.objects.get(supply_id=resp.data["id"])
        assert movement.tipo == StockMovement.Tipo.ENTRADA
        assert movement.cantidad == Decimal("40.00")
        assert movement.cantidad_anterior == Decimal("0")
        assert movement.reason == StockMovement.StockReason.INVENTARIO_INICIAL
        assert movement.user == farm["admin"]

    def test_patch_with_quantity_keeps_the_stock_and_saves_the_rest(self, farm):
        supply = _supply(farm["tenant"], quantity=100)
        resp = _client(farm["operator"]).patch(
            f"{SUPPLIES_URL}{supply.pk}/",
            {"name": "Sal mineral", "quantity": "5", "min_quantity": "20"},
            format="json",
        )
        # Older clients always send `quantity`: it is ignored, not a 400.
        assert resp.status_code == 200
        assert resp.data["quantity"] == "100.00"
        supply.refresh_from_db()
        assert supply.quantity == Decimal("100.00")
        assert supply.name == "Sal mineral"
        assert supply.min_quantity == Decimal("20.00")
        assert not StockMovement.objects.filter(supply=supply).exists()

    def test_bulk_import_records_the_initial_stock(self, farm):
        resp = _client(farm["admin"]).post(
            f"{SUPPLIES_URL}import/",
            {
                "records": [
                    {"name": "A", "category": "alimento", "quantity": "12", "unit": "kg"},
                    {"name": "B", "category": "alimento", "quantity": "0", "unit": "kg"},
                ]
            },
            format="json",
        )
        assert resp.status_code == 201
        assert resp.data["created"] == 2
        a = Supply.objects.get(tenant=farm["tenant"], name="A")
        b = Supply.objects.get(tenant=farm["tenant"], name="B")
        movement = StockMovement.objects.get(supply=a)
        assert movement.cantidad == Decimal("12.00")
        assert movement.reason == StockMovement.StockReason.INVENTARIO_INICIAL
        assert not StockMovement.objects.filter(supply=b).exists()


# ── decrease-stock note ────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestDecreaseStockNote:
    def _url(self, supply):
        return f"{SUPPLIES_URL}{supply.pk}/decrease-stock/"

    def test_note_is_saved_on_the_movement(self, farm):
        supply = _supply(farm["tenant"], quantity=50)
        resp = _client(farm["operator"]).post(
            self._url(supply),
            {"quantity": 5, "reason": "produccion_registrada", "nota": "Lote LT-7"},
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["movement"]["nota"] == "Lote LT-7"
        assert resp.data["cantidad_nueva"] == 45.0
        movement = StockMovement.objects.get(supply=supply)
        assert movement.nota == "Lote LT-7"
        assert movement.reason == StockMovement.StockReason.PRODUCCION_REGISTRADA

    def test_note_is_optional(self, farm):
        supply = _supply(farm["tenant"], quantity=50)
        resp = _client(farm["operator"]).post(
            self._url(supply), {"quantity": 5, "reason": "ajuste_manual"}, format="json"
        )
        assert resp.status_code == 200
        assert StockMovement.objects.get(supply=supply).nota == ""

    def test_non_text_note_is_rejected(self, farm):
        supply = _supply(farm["tenant"], quantity=50)
        resp = _client(farm["operator"]).post(
            self._url(supply),
            {"quantity": 5, "reason": "ajuste_manual", "nota": {"x": 1}},
            format="json",
        )
        assert resp.status_code == 400
        assert "nota" in resp.data["errors"]
        supply.refresh_from_db()
        assert supply.quantity == Decimal("50.00")


# ── Movement list across supplies ──────────────────────────────────────────────


@pytest.mark.django_db
class TestMovementList:
    def test_each_movement_carries_its_supply_and_author(self, farm):
        supply = _supply(farm["tenant"], name="Melaza", code="IN-9", unit="L", quantity=20)
        _movement(farm["tenant"], supply, farm["operator"], cantidad=5)

        resp = _client(farm["admin"]).get(MOVEMENTS_URL)
        assert resp.status_code == 200
        row = _rows(resp.data)[0]
        assert str(row["supply"]) == str(supply.pk)
        assert row["supply_name"] == "Melaza"
        assert row["supply_code"] == "IN-9"
        assert row["supply_unit"] == "L"
        assert row["supply_quantity"] == "25.00"
        assert str(row["user_id"]) == str(farm["operator"].pk)

    def test_per_supply_history_carries_the_same_fields(self, farm):
        supply = _supply(farm["tenant"], name="Melaza")
        _movement(farm["tenant"], supply, farm["admin"])
        resp = _client(farm["admin"]).get(f"{SUPPLIES_URL}{supply.pk}/movements/")
        assert resp.status_code == 200
        assert _rows(resp.data)[0]["supply_name"] == "Melaza"

    def test_facility_param_cuts_by_the_supply_facility(self, farm):
        tenant = farm["tenant"]
        a = Facility.objects.create(tenant=tenant, name="Sede A")
        b = Facility.objects.create(tenant=tenant, name="Sede B")
        in_a = _supply(tenant, name="En A", facility=a)
        in_b = _supply(tenant, name="En B", facility=b)
        _movement(tenant, in_a, farm["admin"])
        _movement(tenant, in_b, farm["admin"])

        resp = _client(farm["admin"]).get(MOVEMENTS_URL, {"facility": str(a.pk)})
        assert resp.status_code == 200
        assert [r["supply_name"] for r in _rows(resp.data)] == ["En A"]

        consolidated = _client(farm["admin"]).get(MOVEMENTS_URL)
        assert len(_rows(consolidated.data)) == 2

    def test_unknown_facility_is_a_400(self, farm):
        other = Tenant.objects.create(name="Otra")
        foreign = Facility.objects.create(tenant=other, name="Ajena")
        resp = _client(farm["admin"]).get(MOVEMENTS_URL, {"facility": str(foreign.pk)})
        assert resp.status_code == 400
        assert resp.data["detail"] == "Sede no encontrada."

    def test_movements_of_a_deleted_supply_are_hidden(self, farm):
        supply = _supply(farm["tenant"])
        movement = _movement(farm["tenant"], supply, farm["admin"])
        supply.soft_delete()

        client = _client(farm["admin"])
        assert _rows(client.get(MOVEMENTS_URL).data) == []
        assert client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/").status_code == 404

    def test_post_to_the_list_is_405(self, farm):
        supply = _supply(farm["tenant"])
        resp = _client(farm["admin"]).post(
            MOVEMENTS_URL,
            {"supply": str(supply.pk), "tipo": "entrada", "cantidad": "5"},
            format="json",
        )
        assert resp.status_code == 405
        assert not StockMovement.objects.exists()


# ── Who can correct a movement ─────────────────────────────────────────────────


@pytest.mark.django_db
class TestMovementAuthorship:
    def test_operator_cannot_touch_someone_elses_movement(self, farm):
        supply = _supply(farm["tenant"], quantity=100)
        movement = _movement(farm["tenant"], supply, farm["other"])
        client = _client(farm["operator"])

        patch = client.patch(f"{MOVEMENTS_URL}{movement.pk}/", {"nota": "x"}, format="json")
        delete = client.delete(f"{MOVEMENTS_URL}{movement.pk}/")
        reverse = client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")

        for resp in (patch, delete, reverse):
            assert resp.status_code == 403
            assert resp.data["detail"] == "Solo quien registró el movimiento puede modificarlo."
        assert StockMovement.objects.filter(supply=supply).count() == 1
        supply.refresh_from_db()
        assert supply.quantity == Decimal("105.00")

    def test_operator_can_reverse_their_own_recent_movement(self, farm):
        supply = _supply(farm["tenant"], quantity=100)
        movement = _movement(farm["tenant"], supply, farm["operator"])
        resp = _client(farm["operator"]).post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")
        assert resp.status_code == 201
        supply.refresh_from_db()
        assert supply.quantity == Decimal("100.00")

    def test_operator_cannot_reverse_after_the_window(self, farm):
        supply = _supply(farm["tenant"], quantity=100)
        movement = _movement(farm["tenant"], supply, farm["operator"])
        later = timezone.now() + timedelta(minutes=11)
        with mock_patch("inventory.views.timezone") as mock_tz:
            mock_tz.now.return_value = later
            resp = _client(farm["operator"]).post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")
        assert resp.status_code == 403
        assert resp.data["detail"] == "Ventana de edición cerrada"
        supply.refresh_from_db()
        assert supply.quantity == Decimal("105.00")

    def test_admin_can_reverse_anyones_old_movement(self, farm):
        supply = _supply(farm["tenant"], quantity=100)
        movement = _movement(farm["tenant"], supply, farm["operator"])
        StockMovement.objects.filter(pk=movement.pk).update(
            created_at=timezone.now() - timedelta(hours=3)
        )
        resp = _client(farm["admin"]).post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")
        assert resp.status_code == 201


# ── Facility cut: bulk-delete and stats ───────────────────────────────────────


@pytest.fixture
def two_facilities(farm):
    tenant = farm["tenant"]
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    scoped = User.objects.create_user(
        email="scoped@stock.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    in_a = _supply(tenant, name="En A", category="alimento", quantity=10, facility=a)
    in_b = _supply(tenant, name="En B", category="alimento", quantity=7, facility=b)
    return {**farm, "a": a, "b": b, "scoped": scoped, "in_a": in_a, "in_b": in_b}


@pytest.mark.django_db
class TestBulkDeleteFacilityScope:
    def test_scoped_user_cannot_delete_another_facilitys_supply(self, two_facilities):
        w = two_facilities
        resp = _client(w["scoped"]).post(
            BULK_DELETE_URL, {"ids": [str(w["in_a"].pk), str(w["in_b"].pk)]}, format="json"
        )
        assert resp.status_code == 400
        # All or nothing: the permitted one is not deleted either.
        w["in_a"].refresh_from_db()
        w["in_b"].refresh_from_db()
        assert w["in_a"].deleted_at is None
        assert w["in_b"].deleted_at is None

    def test_scoped_user_can_delete_within_their_facility(self, two_facilities):
        w = two_facilities
        resp = _client(w["scoped"]).post(
            BULK_DELETE_URL, {"ids": [str(w["in_a"].pk)]}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 1
        w["in_a"].refresh_from_db()
        assert w["in_a"].deleted_at is not None


@pytest.mark.django_db
class TestSupplyStatsFacilityAndDeleted:
    def test_facility_param_cuts_the_totals(self, two_facilities):
        w = two_facilities
        resp = _client(w["admin"]).get(STATS_URL, {"facility": str(w["b"].pk)})
        assert resp.status_code == 200
        assert resp.data == {"categories": ["alimento"], "data": [7.0]}

    def test_without_facility_it_is_consolidated(self, two_facilities):
        w = two_facilities
        resp = _client(w["admin"]).get(STATS_URL)
        assert resp.data == {"categories": ["alimento"], "data": [17.0]}

    def test_scoped_user_asking_for_another_facility_gets_nothing(self, two_facilities):
        w = two_facilities
        resp = _client(w["scoped"]).get(STATS_URL, {"facility": str(w["b"].pk)})
        assert resp.status_code == 200
        assert resp.data == {"categories": [], "data": []}

    def test_unknown_facility_is_a_400(self, two_facilities):
        resp = _client(two_facilities["admin"]).get(STATS_URL, {"facility": "no-es-un-uuid"})
        assert resp.status_code == 400
        assert resp.data["detail"] == "Sede no encontrada."

    def test_deleted_supplies_are_not_counted(self, two_facilities):
        w = two_facilities
        w["in_b"].soft_delete()
        resp = _client(w["admin"]).get(STATS_URL)
        assert resp.data == {"categories": ["alimento"], "data": [10.0]}
