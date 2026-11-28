"""El servidor es dueño del stock de un lote durante toda su vida.

Crear un lote descuenta sus insumos (`tests/test_production_scope_and_stock.py`).
Aquí, lo que faltaba:

- editar `supplies_used` aplica la diferencia por insumo: devuelve lo que bajó o
  salió del lote y descuenta lo que subió o entró;
- borrar el lote (DELETE, `bulk-delete` y el borrado que llega por `/sync/`)
  devuelve todo lo que tenía descontado;
- todo en la misma transacción que la escritura del lote, por REST y por
  `/sync/`, y sin moverse dos veces si la misma escritura se repite.
"""

import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from finance.models import LoteCost
from inventory.models import StockMovement, Supply
from production.models import ProductionBatch
from production.serializers import ProductionBatchSerializer
from production.services import (
    batch_supply_totals,
    delete_batch,
    update_batch,
)

pytestmark = pytest.mark.django_db

BATCHES_URL = "/api/v1/production/batches/"
BULK_DELETE_URL = f"{BATCHES_URL}bulk-delete/"
SYNC_URL = "/api/v1/sync/"
SUMMARY_URL = "/api/v1/finance/summary/"

ENTRADA = StockMovement.Tipo.ENTRADA
SALIDA = StockMovement.Tipo.SALIDA
PRODUCCION = StockMovement.StockReason.PRODUCCION_REGISTRADA


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="Finca Lotes", plan=Tenant.Plan.SEMILLA)


@pytest.fixture
def site(tenant):
    return Facility.objects.create(tenant=tenant, name="Sede A")


@pytest.fixture
def admin(tenant):
    return User.objects.create_user(
        email="admin@lotes.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def operator(tenant):
    return User.objects.create_user(
        email="op@lotes.co", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _supply(tenant, site, quantity="10", **kwargs):
    defaults = dict(
        name=f"Sal {uuid.uuid4().hex[:4]}",
        category="alimento",
        unit="kg",
        facility=site,
    )
    defaults.update(kwargs)
    return Supply.objects.create(tenant=tenant, quantity=Decimal(quantity), **defaults)


def _line(supply, quantity):
    return {
        "name": supply.name,
        "quantity": quantity,
        "unit": supply.unit,
        "supply_id": str(supply.pk),
    }


def _create(user, site, lines, **overrides):
    """Crea el lote por REST: es el alta la que descuenta, como en la app."""
    payload = {
        "date": "2026-05-03",
        "product_type": "leche",
        "quantity": "100",
        "unit": "L",
        "facility": str(site.pk),
        "supplies_used": lines,
    }
    payload.update(overrides)
    resp = _client(user).post(BATCHES_URL, payload, format="json")
    assert resp.status_code == 201, resp.content
    return ProductionBatch.objects.get(pk=resp.data["id"])


def _patch(user, batch, **body):
    return _client(user).patch(f"{BATCHES_URL}{batch.pk}/", body, format="json")


def _push(user, **models):
    resp = _client(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _stock(supply):
    supply.refresh_from_db()
    return supply.quantity


def _movements(supply):
    return list(StockMovement.objects.filter(supply=supply).order_by("created_at"))


def _rejected(data, record_id):
    return next(r for r in data["rejected"] if r["id"] == str(record_id))


# ── La lectura de `supplies_used` ──────────────────────────────────────────────


class TestBatchSupplyTotals:
    def test_groups_the_lines_of_a_supply_and_reads_decimals(self):
        a, b = str(uuid.uuid4()), str(uuid.uuid4())
        lines = [
            {"name": "Sal", "quantity": 0.1, "unit": "kg", "supply_id": a},
            {"name": "Sal", "quantity": 0.2, "unit": "kg", "supply_id": a.upper()},
            {"name": "Melaza", "quantity": 1.25, "unit": "L", "supply_id": b},
        ]

        # 0.1 + 0.2 como float da 0.30000000000000004: aquí es 0.3 exacto.
        assert batch_supply_totals(lines) == {a: Decimal("0.3"), b: Decimal("1.25")}

    def test_ignores_what_no_path_could_have_consumed(self):
        lines = [
            {"name": "Agua", "quantity": 2, "unit": "L"},
            {"name": "Rara", "quantity": 2, "unit": "L", "supply_id": "no-es-uuid"},
            {"name": "Sin cantidad", "unit": "L", "supply_id": str(uuid.uuid4())},
            {"name": "Cero", "quantity": 0, "unit": "L", "supply_id": str(uuid.uuid4())},
            "texto",
        ]

        assert batch_supply_totals(lines) == {}
        assert batch_supply_totals(None) == {}


# ── Editar por REST ────────────────────────────────────────────────────────────


class TestRestUpdate:
    def test_increasing_a_supply_consumes_the_difference(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 9)])

        assert resp.status_code == 200, resp.content
        assert resp.data["version"] == 2
        assert _stock(sal) == Decimal("1")
        alta, edicion = _movements(sal)
        assert (alta.tipo, alta.cantidad) == (SALIDA, Decimal("4"))
        assert edicion.tipo == SALIDA
        assert edicion.reason == PRODUCCION
        assert edicion.cantidad == Decimal("5")
        assert edicion.cantidad_anterior == Decimal("6")
        assert edicion.cantidad_nueva == Decimal("1")
        assert edicion.nota == f"Lote {batch.batch_code}"
        assert edicion.user == admin
        assert edicion.unit_cost is None

    def test_decreasing_a_supply_returns_the_difference(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 1)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("9")
        devolucion = _movements(sal)[-1]
        assert devolucion.tipo == ENTRADA
        assert devolucion.reason == PRODUCCION
        assert devolucion.cantidad == Decimal("3")
        assert devolucion.cantidad_anterior == Decimal("6")
        assert devolucion.cantidad_nueva == Decimal("9")
        assert devolucion.nota == f"Devolución por edición del lote {batch.batch_code}"
        assert devolucion.user == admin
        # Devolver un consumo no es una compra: sin costo, Finanzas no lo cuenta.
        assert devolucion.unit_cost is None

    def test_adding_a_supply_consumes_it_and_leaves_the_others_alone(self, admin, tenant, site):
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "8")
        batch = _create(admin, site, [_line(sal, 4)])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 4), _line(melaza, 2)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1
        assert _stock(melaza) == Decimal("6")
        (salida,) = _movements(melaza)
        assert (salida.tipo, salida.cantidad) == (SALIDA, Decimal("2"))

    def test_removing_a_supply_returns_all_of_it(self, admin, tenant, site):
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "8")
        batch = _create(admin, site, [_line(sal, 4), _line(melaza, 2)])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 4)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("6")
        assert _stock(melaza) == Decimal("8")
        assert [(m.tipo, m.cantidad) for m in _movements(melaza)] == [
            (SALIDA, Decimal("2")),
            (ENTRADA, Decimal("2")),
        ]

    def test_swapping_one_supply_for_another_moves_both(self, admin, tenant, site):
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "8")
        batch = _create(admin, site, [_line(sal, 4)])

        resp = _patch(admin, batch, supplies_used=[_line(melaza, 3)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("10")
        assert _stock(melaza) == Decimal("5")

    def test_repeated_lines_are_compared_by_their_sum(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 2), _line(sal, 2)])
        assert _stock(sal) == Decimal("6")

        resp = _patch(admin, batch, supplies_used=[_line(sal, 3)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("7")
        assert _movements(sal)[-1].cantidad == Decimal("1")

    def test_decimals_stay_exact(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 1.25)])
        assert _stock(sal) == Decimal("8.750")

        resp = _patch(admin, batch, supplies_used=[_line(sal, 0.5)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("9.500")
        assert _movements(sal)[-1].cantidad == Decimal("0.750")

    def test_an_update_without_supplies_used_moves_no_stock(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])

        resp = _patch(admin, batch, notes="solo la nota")

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1
        batch.refresh_from_db()
        assert batch.supplies_used == [_line(sal, 4)]

    def test_sending_the_same_supplies_again_moves_nothing(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        _patch(admin, batch, supplies_used=[_line(sal, 9)])

        again = _patch(admin, batch, supplies_used=[_line(sal, 9)])

        assert again.status_code == 200, again.content
        assert _stock(sal) == Decimal("1")
        assert len(_movements(sal)) == 2

    def test_a_put_applies_the_same_difference(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        body = {
            "date": "2026-05-03",
            "product_type": "leche",
            "quantity": "100",
            "unit": "L",
            "facility": str(site.pk),
            "supplies_used": [_line(sal, 6)],
        }

        resp = _client(admin).put(f"{BATCHES_URL}{batch.pk}/", body, format="json")

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("4")

    def test_free_text_lines_never_move_stock(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        agua = {"name": "Agua", "quantity": 2, "unit": "L"}
        batch = _create(admin, site, [_line(sal, 4), agua])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 4), {**agua, "quantity": 50}])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("6")
        assert StockMovement.objects.count() == 1

    def test_linking_a_free_text_line_to_a_supply_consumes_it(self, admin, tenant, site):
        """Una línea sin `supply_id` no descontó nada: al vincularla al inventario
        entra al lote como un insumo nuevo y se descuenta entera."""
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [{"name": sal.name, "quantity": 4, "unit": "kg"}])
        assert _stock(sal) == Decimal("10")

        resp = _patch(admin, batch, supplies_used=[_line(sal, 4)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("6")

    def test_the_supply_reaches_the_other_devices_without_a_version_bump(self, admin, tenant, site):
        """Como el consumo del alta: mueve `updated_at` (el pull lo entrega) y no
        `version` (una edición offline del insumo no se vuelve conflicto)."""
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        Supply.objects.filter(pk=sal.pk).update(updated_at=timezone.now() - timedelta(hours=1))
        since = timezone.now() - timedelta(minutes=30)

        _patch(admin, batch, supplies_used=[_line(sal, 1)])

        resp = _client(admin).get(SYNC_URL, {"last_sync": since.isoformat(), "models": "supplies"})
        (pulled,) = [row for row in resp.json()["supplies"] if row["id"] == str(sal.pk)]
        assert pulled["quantity"] == "9.000"
        assert pulled["version"] == 1


class TestRestUpdateRefused:
    def test_insufficient_stock_answers_the_create_contract_and_changes_nothing(
        self, admin, tenant, site
    ):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 20)], notes="no debe quedar")

        assert resp.status_code == 400
        body = resp.json()
        assert set(body) == {"detail", "insufficient_supplies"}
        assert isinstance(body["detail"], str) and "Stock insuficiente" in body["detail"]
        # `requested` es lo que falta por descontar (20 - 4), contra lo disponible.
        assert body["insufficient_supplies"] == [
            {
                "supply_id": str(sal.pk),
                "supply_name": sal.name,
                "available": 6.0,
                "requested": 16.0,
            }
        ]
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1
        batch.refresh_from_db()
        assert batch.supplies_used == [_line(sal, 4)]
        assert batch.notes == ""
        assert batch.version == 1

    def test_one_supply_short_undoes_the_return_of_another(self, admin, tenant, site):
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "3")
        batch = _create(admin, site, [_line(sal, 4), _line(melaza, 1)])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 1), _line(melaza, 9)])

        assert resp.status_code == 400
        assert [e["supply_id"] for e in resp.json()["insufficient_supplies"]] == [str(melaza.pk)]
        assert _stock(sal) == Decimal("6")
        assert _stock(melaza) == Decimal("2")
        assert StockMovement.objects.count() == 2

    def test_what_fits_exactly_is_accepted(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])

        resp = _patch(admin, batch, supplies_used=[_line(sal, 10)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("0")

    def test_consuming_more_of_a_deleted_supply_is_refused(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        sal.soft_delete()

        resp = _patch(admin, batch, supplies_used=[_line(sal, 5)])

        assert resp.status_code == 400
        assert "no existe en tu inventario" in resp.json()["errors"]["supplies_used"][0]
        assert _stock(sal) == Decimal("6")
        batch.refresh_from_db()
        assert batch.supplies_used == [_line(sal, 4)]

    def test_a_supply_of_another_tenant_is_refused(self, admin, tenant, site):
        other = Tenant.objects.create(name="Otra finca")
        foreign = Supply.objects.create(
            tenant=other, name="Ajeno", category="alimento", unit="kg", quantity=Decimal("10")
        )
        batch = _create(admin, site, [])

        resp = _patch(admin, batch, supplies_used=[_line(foreign, 1)])

        assert resp.status_code == 400
        assert "supplies_used" in resp.json()["errors"]
        assert _stock(foreign) == Decimal("10")

    def test_taking_a_deleted_supply_out_of_the_batch_gives_nothing_back(self, admin, tenant, site):
        """Quitar la línea no se bloquea, pero a un insumo borrado no se le
        devuelve nada ni queda movimiento, igual que al borrar una vacuna."""
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "8")
        batch = _create(admin, site, [_line(sal, 4), _line(melaza, 2)])
        sal.soft_delete()

        resp = _patch(admin, batch, supplies_used=[_line(melaza, 1)])

        assert resp.status_code == 200, resp.content
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1
        assert _stock(melaza) == Decimal("7")


class TestRestUpdateFacilityScope:
    @pytest.fixture
    def world(self, tenant, site, admin, operator):
        other = Facility.objects.create(tenant=tenant, name="Sede B")
        UserFacilityPermission.objects.create(tenant=tenant, user=operator, facility=site)
        mine = _supply(tenant, site, "10")
        foreign = _supply(tenant, other, "10")
        # El admin no está acotado: su lote de la sede A descuenta de las dos.
        batch = _create(admin, site, [_line(mine, 2), _line(foreign, 4)])
        return SimpleNamespace(batch=batch, mine=mine, foreign=foreign)

    def test_a_scoped_user_cannot_consume_more_of_another_facility(self, operator, world):
        resp = _patch(
            operator,
            world.batch,
            supplies_used=[_line(world.mine, 2), _line(world.foreign, 5)],
        )

        assert resp.status_code == 400
        assert "supplies_used" in resp.json()["errors"]
        assert _stock(world.foreign) == Decimal("6")

    def test_a_scoped_user_returns_what_the_batch_took_from_another_facility(self, operator, world):
        """Devolver deshace un consumo del propio lote, que sí puede editar."""
        resp = _patch(
            operator,
            world.batch,
            supplies_used=[_line(world.mine, 3), _line(world.foreign, 1)],
        )

        assert resp.status_code == 200, resp.content
        assert _stock(world.mine) == Decimal("7")
        assert _stock(world.foreign) == Decimal("9")


# ── Borrar por REST ────────────────────────────────────────────────────────────


class TestRestDelete:
    def test_delete_returns_everything_the_batch_had_consumed(self, admin, tenant, site):
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "8")
        batch = _create(admin, site, [_line(sal, 4), _line(melaza, 2)])

        resp = _client(admin).delete(f"{BATCHES_URL}{batch.pk}/")

        assert resp.status_code == 204
        batch.refresh_from_db()
        assert batch.deleted_at is not None
        assert _stock(sal) == Decimal("10")
        assert _stock(melaza) == Decimal("8")
        devolucion = _movements(sal)[-1]
        assert devolucion.tipo == ENTRADA
        assert devolucion.reason == PRODUCCION
        assert devolucion.cantidad == Decimal("4")
        assert devolucion.nota == f"Devolución por borrado del lote {batch.batch_code}"
        assert devolucion.unit_cost is None
        sal.refresh_from_db()
        assert sal.version == 1

    def test_delete_returns_what_the_last_edit_left_consumed(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        _patch(admin, batch, supplies_used=[_line(sal, 9)])
        assert _stock(sal) == Decimal("1")

        resp = _client(admin).delete(f"{BATCHES_URL}{batch.pk}/")

        assert resp.status_code == 204
        assert _stock(sal) == Decimal("10")

    def test_a_second_delete_is_a_404_and_returns_nothing_more(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        _client(admin).delete(f"{BATCHES_URL}{batch.pk}/")

        resp = _client(admin).delete(f"{BATCHES_URL}{batch.pk}/")

        assert resp.status_code == 404
        assert _stock(sal) == Decimal("10")
        assert len(_movements(sal)) == 2

    def test_two_deletes_of_the_same_copy_return_once(self, admin, tenant, site):
        """Dos DELETE simultáneos leen el lote vivo: el segundo lo encuentra ya
        borrado al bloquear la fila."""
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        stale = ProductionBatch.objects.get(pk=batch.pk)

        delete_batch(tenant, batch, admin)
        with pytest.raises(NotFound):
            delete_batch(tenant, stale, admin)

        assert _stock(sal) == Decimal("10")
        assert len(_movements(sal)) == 2

    def test_a_deleted_supply_does_not_block_the_delete(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _create(admin, site, [_line(sal, 4)])
        sal.soft_delete()

        resp = _client(admin).delete(f"{BATCHES_URL}{batch.pk}/")

        assert resp.status_code == 204
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1

    def test_bulk_delete_returns_the_stock_of_every_batch(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        first = _create(admin, site, [_line(sal, 4)])
        second = _create(admin, site, [_line(sal, 3)])
        assert _stock(sal) == Decimal("3")

        resp = _client(admin).post(
            BULK_DELETE_URL, {"ids": [str(first.pk), str(second.pk)]}, format="json"
        )

        assert resp.status_code == 200, resp.content
        assert resp.data["deleted_count"] == 2
        assert _stock(sal) == Decimal("10")
        notas = {m.nota for m in _movements(sal) if m.tipo == ENTRADA}
        assert notas == {
            f"Devolución por borrado del lote {first.batch_code}",
            f"Devolución por borrado del lote {second.batch_code}",
        }

    def test_a_bulk_delete_that_fails_returns_nothing(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        first = _create(admin, site, [_line(sal, 4)])
        second = _create(admin, site, [_line(sal, 3)])
        original = ProductionBatch.soft_delete
        calls = []

        def failing(self):
            calls.append(self.pk)
            if len(calls) == 2:
                raise RuntimeError("boom")
            return original(self)

        client = _client(admin)
        client.raise_request_exception = False
        with patch.object(ProductionBatch, "soft_delete", failing):
            resp = client.post(
                BULK_DELETE_URL, {"ids": [str(first.pk), str(second.pk)]}, format="json"
            )

        assert resp.status_code == 500
        assert _stock(sal) == Decimal("3")
        assert not StockMovement.objects.filter(supply=sal, tipo=ENTRADA).exists()
        assert ProductionBatch.objects.filter(deleted_at__isnull=True).count() == 2


# ── Dos escrituras simultáneas del mismo lote ──────────────────────────────────


class TestConcurrentRestWrites:
    def _serializer(self, instance, tenant, user, data):
        request = SimpleNamespace(tenant=tenant, user=user)
        serializer = ProductionBatchSerializer(
            instance, data=data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        return serializer

    def test_the_difference_is_taken_from_the_stored_row_not_from_a_stale_copy(
        self, admin, tenant, site
    ):
        """Dos PATCH leen el lote con 4. El primero lo deja en 9; el segundo, que
        pide 6, tiene que devolver 3 (9 -> 6), no descontar 2 (4 -> 6)."""
        sal = _supply(tenant, site, "20")
        batch = _create(admin, site, [_line(sal, 4)])
        stale = ProductionBatch.objects.get(pk=batch.pk)
        assert _patch(admin, batch, supplies_used=[_line(sal, 9)]).status_code == 200
        assert _stock(sal) == Decimal("11")

        serializer = self._serializer(stale, tenant, admin, {"supplies_used": [_line(sal, 6)]})
        update_batch(serializer, tenant, admin)

        assert _stock(sal) == Decimal("14")
        batch.refresh_from_db()
        assert batch.supplies_used == [_line(sal, 6)]
        assert batch.version == 3

    def test_a_stale_copy_does_not_write_back_the_supplies_it_read(self, admin, tenant, site):
        """El segundo PATCH solo trae la nota: no puede dejar guardado el 4 que
        leyó, o lo guardado dejaría de ser lo descontado."""
        sal = _supply(tenant, site, "20")
        batch = _create(admin, site, [_line(sal, 4)])
        stale = ProductionBatch.objects.get(pk=batch.pk)
        assert _patch(admin, batch, supplies_used=[_line(sal, 9)]).status_code == 200

        serializer = self._serializer(stale, tenant, admin, {"notes": "otra pestaña"})
        update_batch(serializer, tenant, admin)

        batch.refresh_from_db()
        assert batch.notes == "otra pestaña"
        assert batch.supplies_used == [_line(sal, 9)]
        assert _stock(sal) == Decimal("11")

    def test_an_update_of_a_batch_deleted_meanwhile_is_a_404(self, admin, tenant, site):
        sal = _supply(tenant, site, "20")
        batch = _create(admin, site, [_line(sal, 4)])
        stale = ProductionBatch.objects.get(pk=batch.pk)
        delete_batch(tenant, batch, admin)

        serializer = self._serializer(stale, tenant, admin, {"supplies_used": [_line(sal, 9)]})
        with pytest.raises(NotFound), transaction.atomic():
            update_batch(serializer, tenant, admin)

        assert _stock(sal) == Decimal("20")
        batch.refresh_from_db()
        assert batch.deleted_at is not None


# ── Finanzas: el costo del lote sigue a los insumos, el P&L no se mueve ────────


class TestFinanceFollows:
    def test_lote_cost_follows_the_edited_supplies(self, admin, tenant, site):
        sal = _supply(tenant, site, "10", unit_cost=Decimal("100"))
        batch = _create(admin, site, [_line(sal, 4)], cost="50", sale_price="20")
        assert LoteCost.objects.get(batch=batch).supplies_cost == Decimal("400")

        _patch(admin, batch, supplies_used=[_line(sal, 9)])
        cost = LoteCost.objects.get(batch=batch)
        assert cost.supplies_cost == Decimal("900")
        assert cost.total_cost == Decimal("950")

        _patch(admin, batch, supplies_used=[_line(sal, 1)])
        assert LoteCost.objects.get(batch=batch).supplies_cost == Decimal("100")

    def test_returns_are_neither_income_nor_expense(self, admin, tenant, site):
        """Lo que un lote consume entra en su costo, no en el gasto en insumos.
        Editar y borrar el lote mueve stock, no dinero: la cifra no cambia."""
        # Por REST, como en la app: el alta deja su "Inventario inicial" con costo.
        resp = _client(admin).post(
            "/api/v1/inventory/supplies/",
            {
                "name": "Sal",
                "category": "alimento",
                "unit": "kg",
                "quantity": "10",
                "min_quantity": "0",
                "unit_cost": "100",
                "facility": str(site.pk),
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content
        sal = Supply.objects.get(pk=resp.data["id"])
        today = timezone.localdate().isoformat()
        batch = _create(admin, site, [_line(sal, 4)], date=today, cost="0", sale_price="0")

        def summary():
            data = _client(admin).get(SUMMARY_URL).data
            return data["gastos"], data["ingresos_mes"]

        before = summary()
        assert before[0]["insumos"] == 0.0

        _patch(admin, batch, supplies_used=[_line(sal, 1)])
        assert summary() == before
        _patch(admin, batch, supplies_used=[_line(sal, 7)])
        assert summary() == before
        _client(admin).delete(f"{BATCHES_URL}{batch.pk}/")

        assert _stock(sal) == Decimal("10")
        assert summary() == before
        assert not StockMovement.objects.filter(reason=PRODUCCION, unit_cost__isnull=False).exists()


# ── Lo mismo por /sync/ ────────────────────────────────────────────────────────


def _sync_batch(user, site, lines, **overrides):
    """Crea el lote por el push, como un dispositivo sin conexión."""
    payload = {
        "id": str(uuid.uuid4()),
        "date": "2026-01-10",
        "product_type": "leche",
        "quantity": "10",
        "unit": "L",
        "facility": str(site.pk),
        "supplies_used": lines,
    }
    payload.update(overrides)
    data = _push(user, production_batches=[payload])
    assert data["accepted"] == [payload["id"]], data
    return ProductionBatch.objects.get(pk=payload["id"])


class TestSyncUpdate:
    def test_increasing_a_supply_consumes_the_difference(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        data = _push(
            admin,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(sal, 9)], "version": 1}
            ],
        )

        assert data["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("1")
        edicion = _movements(sal)[-1]
        assert (edicion.tipo, edicion.reason, edicion.cantidad) == (
            SALIDA,
            PRODUCCION,
            Decimal("5"),
        )
        assert edicion.nota == f"Lote {batch.batch_code}"
        assert edicion.unit_cost is None
        batch.refresh_from_db()
        assert batch.version == 2

    def test_decreasing_a_supply_returns_the_difference(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        data = _push(
            admin,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(sal, 1)], "version": 1}
            ],
        )

        assert data["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("9")
        devolucion = _movements(sal)[-1]
        assert (devolucion.tipo, devolucion.reason, devolucion.cantidad) == (
            ENTRADA,
            PRODUCCION,
            Decimal("3"),
        )
        assert devolucion.nota == f"Devolución por edición del lote {batch.batch_code}"
        assert devolucion.unit_cost is None

    def test_adding_and_removing_supplies(self, admin, tenant, site):
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "8")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        added = _push(
            admin,
            production_batches=[
                {
                    "id": str(batch.pk),
                    "supplies_used": [_line(sal, 4), _line(melaza, 2)],
                    "version": 1,
                }
            ],
        )
        assert added["accepted"] == [str(batch.pk)]
        assert (_stock(sal), _stock(melaza)) == (Decimal("6"), Decimal("6"))

        removed = _push(
            admin,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(melaza, 2)], "version": 2}
            ],
        )
        assert removed["accepted"] == [str(batch.pk)]
        assert (_stock(sal), _stock(melaza)) == (Decimal("10"), Decimal("6"))

    def test_an_update_without_supplies_used_moves_no_stock(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        data = _push(
            admin, production_batches=[{"id": str(batch.pk), "notes": "nota", "version": 1}]
        )

        assert data["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1

    def test_a_replayed_push_applies_once(self, admin, tenant, site):
        """La respuesta del primer push se perdió y el cliente lo reenvía tal
        cual, con la `version` de antes: es un conflicto y no mueve nada."""
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        record = {"id": str(batch.pk), "supplies_used": [_line(sal, 9)], "version": 1}
        first = _push(admin, production_batches=[record])
        assert first["accepted"] == [str(batch.pk)]

        replay = _push(admin, production_batches=[record])

        assert replay["accepted"] == []
        assert [c["id"] for c in replay["conflicts"]] == [str(batch.pk)]
        assert _stock(sal) == Decimal("1")
        assert len(_movements(sal)) == 2

    def test_the_same_supplies_on_the_current_version_move_nothing(self, admin, tenant, site):
        """Aunque el reenvío llegue con la `version` vigente: lo guardado ya es
        lo que trae, la diferencia es cero."""
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        _push(
            admin,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(sal, 9)], "version": 1}
            ],
        )

        again = _push(
            admin,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(sal, 9)], "version": 2}
            ],
        )

        assert again["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("1")
        assert len(_movements(sal)) == 2

    def test_a_replayed_creation_consumes_once(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        record = {
            "id": str(batch.pk),
            "date": "2026-01-10",
            "product_type": "leche",
            "quantity": "10",
            "unit": "L",
            "facility": str(site.pk),
            "supplies_used": [_line(sal, 4)],
            "version": 1,
        }

        replay = _push(admin, production_batches=[record])

        assert replay["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1

    def test_a_creation_replayed_after_an_edit_applies_only_the_difference(
        self, admin, tenant, site
    ):
        """El alta llegó, su respuesta no, y el usuario cambió el lote antes del
        reintento: el servidor ya descontó 4 y ahora descuenta los 2 que faltan."""
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        replay = _push(
            admin,
            production_batches=[
                {
                    "id": str(batch.pk),
                    "date": "2026-01-10",
                    "product_type": "leche",
                    "quantity": "10",
                    "unit": "L",
                    "facility": str(site.pk),
                    "supplies_used": [_line(sal, 6)],
                    "version": 1,
                }
            ],
        )

        assert replay["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("4")

    def test_a_stale_version_is_a_conflict_and_moves_nothing(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        assert _patch(admin, batch, notes="otro dispositivo").status_code == 200

        data = _push(
            admin,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(sal, 9)], "version": 1}
            ],
        )

        assert data["accepted"] == []
        (conflict,) = data["conflicts"]
        assert conflict["id"] == str(batch.pk)
        assert conflict["supplies_used"] == [_line(sal, 4)]
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1

    def test_insufficient_stock_is_rejected_and_changes_nothing(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        data = _push(
            admin,
            production_batches=[
                {
                    "id": str(batch.pk),
                    "supplies_used": [_line(sal, 20)],
                    "notes": "no debe quedar",
                    "version": 1,
                }
            ],
        )

        assert data["accepted"] == []
        rejected = _rejected(data, batch.pk)
        assert "Stock insuficiente" in rejected["detail"]
        assert rejected["errors"]["insufficient_supplies"] == [
            {
                "supply_id": str(sal.pk),
                "supply_name": sal.name,
                "available": 6.0,
                "requested": 16.0,
            }
        ]
        # La copia del servidor, para que el cliente deshaga su edición.
        assert rejected["record"]["supplies_used"] == [_line(sal, 4)]
        assert rejected["record"]["version"] == 1
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1
        batch.refresh_from_db()
        assert batch.notes == ""
        assert batch.version == 1

    def test_a_save_that_fails_undoes_the_stock_it_had_moved(self, admin, tenant, site):
        """La devolución corre antes de guardar: si el guardado no pasa, el
        savepoint del registro la deshace con él."""
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        with patch.object(ProductionBatch, "save", side_effect=RuntimeError("boom")):
            data = _push(
                admin,
                production_batches=[
                    {"id": str(batch.pk), "supplies_used": [_line(sal, 1)], "version": 1}
                ],
            )

        # Un error inesperado no cae en ninguna lista: el cliente lo reintenta.
        assert data["accepted"] == [] and data["rejected"] == [] and data["conflicts"] == []
        assert _stock(sal) == Decimal("6")
        assert len(_movements(sal)) == 1

    def test_readonly_cannot_move_stock_through_an_edit(self, admin, tenant, site):
        reader = User.objects.create_user(
            email="ro@lotes.co", password="pass1234", tenant=tenant, role=User.Role.READONLY
        )
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        data = _push(
            reader,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(sal, 1)], "version": 1}
            ],
        )

        assert _rejected(data, batch.pk)["record"]["supplies_used"] == [_line(sal, 4)]
        assert _stock(sal) == Decimal("6")

    def test_a_scoped_user_cannot_consume_more_of_another_facility(
        self, admin, operator, tenant, site
    ):
        other = Facility.objects.create(tenant=tenant, name="Sede B")
        UserFacilityPermission.objects.create(tenant=tenant, user=operator, facility=site)
        foreign = _supply(tenant, other, "10")
        batch = _sync_batch(admin, site, [_line(foreign, 4)])

        more = _push(
            operator,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(foreign, 5)], "version": 1}
            ],
        )
        assert "supplies_used" in _rejected(more, batch.pk)["errors"]
        assert _stock(foreign) == Decimal("6")

        less = _push(
            operator,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(foreign, 1)], "version": 1}
            ],
        )
        assert less["accepted"] == [str(batch.pk)]
        assert _stock(foreign) == Decimal("9")

    def test_the_rest_of_the_push_survives_a_refused_batch(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        short = _sync_batch(admin, site, [_line(sal, 4)])
        fine = _sync_batch(admin, site, [_line(sal, 2)])

        data = _push(
            admin,
            production_batches=[
                {"id": str(short.pk), "supplies_used": [_line(sal, 50)], "version": 1},
                {"id": str(fine.pk), "supplies_used": [_line(sal, 1)], "version": 1},
            ],
        )

        assert data["accepted"] == [str(fine.pk)]
        assert _rejected(data, short.pk)
        assert _stock(sal) == Decimal("5")


class TestSyncDelete:
    def _delete(self, batch, version):
        return {
            "id": str(batch.pk),
            "deleted_at": timezone.now().isoformat(),
            "version": version,
        }

    def test_the_soft_delete_returns_everything(self, admin, tenant, site):
        sal, melaza = _supply(tenant, site, "10"), _supply(tenant, site, "8")
        batch = _sync_batch(admin, site, [_line(sal, 4), _line(melaza, 2)])

        data = _push(admin, production_batches=[self._delete(batch, 1)])

        assert data["accepted"] == [str(batch.pk)]
        batch.refresh_from_db()
        assert batch.deleted_at is not None
        assert (_stock(sal), _stock(melaza)) == (Decimal("10"), Decimal("8"))
        devolucion = _movements(sal)[-1]
        assert (devolucion.tipo, devolucion.reason, devolucion.cantidad) == (
            ENTRADA,
            PRODUCCION,
            Decimal("4"),
        )
        assert devolucion.nota == f"Devolución por borrado del lote {batch.batch_code}"
        assert devolucion.unit_cost is None

    def test_a_replayed_delete_returns_once(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        record = self._delete(batch, 1)
        _push(admin, production_batches=[record])

        replay = _push(admin, production_batches=[record])

        assert replay["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("10")
        assert len(_movements(sal)) == 2

    def test_a_delete_after_a_rest_delete_returns_nothing_more(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        assert _client(admin).delete(f"{BATCHES_URL}{batch.pk}/").status_code == 204

        data = _push(admin, production_batches=[self._delete(batch, 1)])

        assert data["accepted"] == [str(batch.pk)]
        assert _stock(sal) == Decimal("10")
        assert len(_movements(sal)) == 2

    def test_a_stale_delete_is_a_conflict_and_returns_nothing(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        assert _patch(admin, batch, notes="otro dispositivo").status_code == 200

        data = _push(admin, production_batches=[self._delete(batch, 1)])

        assert data["accepted"] == []
        assert [c["id"] for c in data["conflicts"]] == [str(batch.pk)]
        batch.refresh_from_db()
        assert batch.deleted_at is None
        assert _stock(sal) == Decimal("6")

    def test_a_delete_refused_by_role_returns_nothing(self, admin, operator, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])

        data = _push(operator, production_batches=[self._delete(batch, 1)])

        assert _rejected(data, batch.pk)["record"]["id"] == str(batch.pk)
        batch.refresh_from_db()
        assert batch.deleted_at is None
        assert _stock(sal) == Decimal("6")

    def test_created_and_deleted_offline_never_touches_the_stock(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        record = {
            "id": str(uuid.uuid4()),
            "date": "2026-01-10",
            "product_type": "leche",
            "quantity": "10",
            "unit": "L",
            "facility": str(site.pk),
            "supplies_used": [_line(sal, 4)],
            "deleted_at": timezone.now().isoformat(),
            "version": 1,
        }

        data = _push(admin, production_batches=[record])

        assert data["accepted"] == [record["id"]]
        assert _stock(sal) == Decimal("10")
        assert not StockMovement.objects.exists()

    def test_edit_then_delete_through_sync_ends_where_it_started(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        _push(
            admin,
            production_batches=[
                {"id": str(batch.pk), "supplies_used": [_line(sal, 7.5)], "version": 1}
            ],
        )
        assert _stock(sal) == Decimal("2.500")

        _push(admin, production_batches=[self._delete(batch, 2)])

        assert _stock(sal) == Decimal("10.000")
        assert [(m.tipo, m.cantidad) for m in _movements(sal)] == [
            (SALIDA, Decimal("4")),
            (SALIDA, Decimal("3.5")),
            (ENTRADA, Decimal("7.5")),
        ]


class TestSyncVoid:
    """Anular sin conexión: el dispositivo encola un update con `voided_at` y
    el push hace lo mismo que `POST .../void/`."""

    def _sale(self, tenant, site, batch):
        from finance.models import Sale

        return Sale.objects.create(
            tenant=tenant,
            facility=site,
            batch=batch,
            date="2026-01-11",
            product="Leche",
            quantity=Decimal("2"),
            unit_price=Decimal("100"),
            total=Decimal("200"),
        )

    def test_an_offline_void_returns_stock_and_deletes_its_sales(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")
        batch = _sync_batch(admin, site, [_line(sal, 4)])
        sale = self._sale(tenant, site, batch)
        batch.refresh_from_db()

        data = _push(
            admin,
            production_batches=[
                {
                    "id": str(batch.pk),
                    "voided_at": "2026-01-12",
                    "void_reason": "Duplicado",
                    "supplies_used": [_line(sal, 4)],
                    "version": batch.version,
                }
            ],
        )

        assert data["accepted"] == [str(batch.pk)], data
        batch.refresh_from_db()
        assert (batch.status, batch.void_reason) == ("anulado", "Duplicado")
        assert str(batch.voided_at) == "2026-01-12"
        assert _stock(sal) == Decimal("10")
        sale.refresh_from_db()
        assert sale.deleted_at is not None

    def test_only_an_admin_voids_offline(self, admin, operator, tenant, site):
        batch = _sync_batch(admin, site, [])

        data = _push(
            operator,
            production_batches=[
                {"id": str(batch.pk), "voided_at": "2026-01-12", "version": batch.version}
            ],
        )

        assert _rejected(data, batch.pk)
        batch.refresh_from_db()
        assert batch.voided_at is None

    def test_created_and_voided_offline_consumes_nothing(self, admin, tenant, site):
        sal = _supply(tenant, site, "10")

        batch = _sync_batch(
            admin, site, [_line(sal, 4)], voided_at="2026-01-12", void_reason="Error"
        )

        assert batch.status == "anulado"
        assert _stock(sal) == Decimal("10")
