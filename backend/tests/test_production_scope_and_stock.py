"""Producción: recorte por sede en bulk-delete y el descuento atómico de insumos.

`bulk-delete` filtraba solo por tenant, así que un usuario acotado a la sede A
podía borrar lotes de la B con solo conocer su id. El descuento de insumos en el
create es el camino que ahora usa el front en lugar de `decrease-stock`: tiene
que aplicar el mismo recorte que ese endpoint y dejar el mismo movimiento.
"""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from inventory.models import StockMovement, Supply
from production.models import ProductionBatch

BATCHES_URL = "/api/v1/production/batches/"
BULK_DELETE_URL = "/api/v1/production/batches/bulk-delete/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Dos Sedes", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    boss = User.objects.create_user(
        email="boss@dos.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    scoped = User.objects.create_user(
        email="scoped@dos.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    # `bulk-delete` es solo de Admin: el recorte por sede se prueba con un Admin
    # acotado a la sede A, no con el operario.
    scoped_admin = User.objects.create_user(
        email="scoped-admin@dos.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped_admin, facility=a)

    batches = {}
    supplies = {}
    for facility, tag in ((a, "A"), (b, "B")):
        batches[tag] = ProductionBatch.objects.create(
            tenant=tenant,
            batch_code=f"LT-{tag}",
            product_type="leche",
            quantity=Decimal("100.00"),
            unit="L",
            date=date(2026, 5, 3),
            facility=facility,
        )
        supplies[tag] = Supply.objects.create(
            tenant=tenant,
            code=f"IN-{tag}",
            name="Concentrado",
            category="alimento",
            quantity=Decimal("50.00"),
            min_quantity=Decimal("0.00"),
            unit="kg",
            facility=facility,
        )
    return {
        "tenant": tenant,
        "a": a,
        "b": b,
        "boss": boss,
        "scoped": scoped,
        "scoped_admin": scoped_admin,
        "batches": batches,
        "supplies": supplies,
    }


def _payload_consuming(supply, quantity=12, **overrides):
    payload = {
        "date": "2026-05-03",
        "product_type": "leche",
        "quantity": "100.00",
        "unit": "L",
        "supplies_used": [
            {
                "name": supply.name,
                "quantity": quantity,
                "unit": supply.unit,
                "supply_id": str(supply.id),
            }
        ],
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
class TestBulkDeleteFacilityScope:
    def test_scoped_user_cannot_delete_a_batch_of_another_facility(self, world):
        other = world["batches"]["B"]
        resp = _api(world["scoped_admin"]).post(
            BULK_DELETE_URL, {"ids": [str(other.id)]}, format="json"
        )

        assert resp.status_code == 400
        assert isinstance(resp.data["detail"], str)
        other.refresh_from_db()
        assert other.deleted_at is None

    def test_mixing_an_allowed_and_a_forbidden_id_deletes_nothing(self, world):
        mine, other = world["batches"]["A"], world["batches"]["B"]
        resp = _api(world["scoped_admin"]).post(
            BULK_DELETE_URL, {"ids": [str(mine.id), str(other.id)]}, format="json"
        )

        assert resp.status_code == 400
        mine.refresh_from_db()
        other.refresh_from_db()
        assert mine.deleted_at is None
        assert other.deleted_at is None

    def test_scoped_user_deletes_a_batch_of_their_own_facility(self, world):
        mine = world["batches"]["A"]
        resp = _api(world["scoped_admin"]).post(
            BULK_DELETE_URL, {"ids": [str(mine.id)]}, format="json"
        )

        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 1
        mine.refresh_from_db()
        assert mine.deleted_at is not None

    def test_unscoped_user_still_deletes_across_facilities(self, world):
        ids = [str(b.id) for b in world["batches"].values()]
        resp = _api(world["boss"]).post(BULK_DELETE_URL, {"ids": ids}, format="json")

        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 2


@pytest.mark.django_db
class TestBatchSupplyConsumption:
    def test_create_records_the_consumption_as_a_stock_movement(self, world):
        supply = world["supplies"]["A"]
        resp = _api(world["boss"]).post(
            BATCHES_URL, _payload_consuming(supply, 12, facility=str(world["a"].id)), format="json"
        )

        assert resp.status_code == 201
        assert resp.data["insumos_descuentos"] == [
            {
                "supply_id": str(supply.id),
                "supply_name": "Concentrado",
                "quantity_decreased": 12.0,
                "remaining": 38.0,
            }
        ]
        movement = StockMovement.objects.get(supply=supply)
        assert movement.tipo == StockMovement.Tipo.SALIDA
        assert movement.reason == StockMovement.StockReason.PRODUCCION_REGISTRADA
        assert movement.cantidad == Decimal("12.00")
        assert movement.cantidad_anterior == Decimal("50.00")
        assert movement.cantidad_nueva == Decimal("38.00")
        assert movement.user == world["boss"]
        assert movement.nota == f"Lote {resp.data['batch_code']}"

    def test_decimal_quantities_keep_their_cents(self, world):
        supply = world["supplies"]["A"]
        resp = _api(world["boss"]).post(BATCHES_URL, _payload_consuming(supply, 1.5), format="json")

        assert resp.status_code == 201
        supply.refresh_from_db()
        assert supply.quantity == Decimal("48.50")
        assert StockMovement.objects.get(supply=supply).cantidad == Decimal("1.50")

    def test_rejected_create_leaves_no_movement(self, world):
        supply = world["supplies"]["A"]
        resp = _api(world["boss"]).post(BATCHES_URL, _payload_consuming(supply, 500), format="json")

        assert resp.status_code == 400
        assert "insufficient_supplies" in resp.data
        assert not StockMovement.objects.filter(supply=supply).exists()

    def test_scoped_user_cannot_consume_a_supply_of_another_facility(self, world):
        other = world["supplies"]["B"]
        resp = _api(world["scoped"]).post(
            BATCHES_URL, _payload_consuming(other, 5, facility=str(world["a"].id)), format="json"
        )

        assert resp.status_code == 400
        assert isinstance(resp.data["detail"], str)
        other.refresh_from_db()
        assert other.quantity == Decimal("50.00")
        assert not StockMovement.objects.filter(supply=other).exists()
        assert not ProductionBatch.objects.filter(batch_code__startswith="LCH-").exists()

    def test_scoped_user_consumes_a_supply_of_their_own_facility(self, world):
        mine = world["supplies"]["A"]
        resp = _api(world["scoped"]).post(
            BATCHES_URL, _payload_consuming(mine, 5, facility=str(world["a"].id)), format="json"
        )

        assert resp.status_code == 201
        mine.refresh_from_db()
        assert mine.quantity == Decimal("45.00")

    def test_a_deleted_supply_cannot_be_consumed(self, world):
        supply = world["supplies"]["A"]
        supply.soft_delete()
        resp = _api(world["boss"]).post(BATCHES_URL, _payload_consuming(supply, 5), format="json")

        assert resp.status_code == 400
        supply.refresh_from_db()
        assert supply.quantity == Decimal("50.00")

    def test_repeated_supply_line_is_validated_by_the_sum(self, world):
        """Dos líneas del mismo insumo caben cada una por separado (30 de 50),
        pero su suma (60) no: se rechaza con `requested` agrupado, no con la
        cantidad de una sola línea."""
        supply = world["supplies"]["A"]
        payload = _payload_consuming(supply, 30, facility=str(world["a"].id))
        payload["supplies_used"].append(dict(payload["supplies_used"][0]))
        batches_before = ProductionBatch.objects.count()

        resp = _api(world["boss"]).post(BATCHES_URL, payload, format="json")

        assert resp.status_code == 400
        entries = resp.data["insufficient_supplies"]
        assert len(entries) == 1
        assert entries[0]["supply_id"] == str(supply.id)
        assert entries[0]["available"] == 50.0
        assert entries[0]["requested"] == 60.0
        supply.refresh_from_db()
        assert supply.quantity == Decimal("50.00")
        assert not StockMovement.objects.filter(supply=supply).exists()
        assert ProductionBatch.objects.count() == batches_before

    def test_repeated_supply_line_whose_sum_fits_discounts_the_total(self, world):
        supply = world["supplies"]["A"]
        payload = _payload_consuming(supply, 20, facility=str(world["a"].id))
        payload["supplies_used"].append(dict(payload["supplies_used"][0]))

        resp = _api(world["boss"]).post(BATCHES_URL, payload, format="json")

        assert resp.status_code == 201
        supply.refresh_from_db()
        assert supply.quantity == Decimal("10.00")
        assert StockMovement.objects.filter(supply=supply).count() == 2
