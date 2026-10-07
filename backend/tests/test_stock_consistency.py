"""Consistencia del stock de insumos entre REST, `/sync/` y el borrado.

- El consumo de insumos al crear un lote o una vacuna (REST o push de `/sync/`)
  mueve `updated_at` del insumo, así que el pull lo entrega a los demás
  dispositivos. No sube `version`: es consecuencia de crear otro registro.
- Borrar un registro de vacuna devuelve al insumo lo que su creación descontó,
  en la misma transacción y con un movimiento de entrada que nombra el registro.
- `bulk-delete` de insumos exige Admin, como el DELETE individual, y deja una
  línea de auditoría por insumo.
- "Stock bajo" es `quantity < min_quantity` en el flag `is_low_stock` y en los
  filtros `?low_stock=true` y `?status=`.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import call, patch

import pytest
from django.utils import timezone
from rest_framework.exceptions import NotFound
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from health.models import VaccineRecord
from health.services import delete_vaccine_record
from inventory.models import StockMovement, Supply

pytestmark = pytest.mark.django_db

SYNC_URL = "/api/v1/sync/"
SUPPLIES_URL = "/api/v1/inventory/supplies/"
BULK_DELETE_URL = f"{SUPPLIES_URL}bulk-delete/"
BATCHES_URL = "/api/v1/production/batches/"
VACCINES_URL = "/api/v1/health/vaccines/"

# Fechas fijas en el pasado: nada de esto depende del día en que corre.
APPLIED_AT = "2026-01-10T10:00:00-05:00"
EXPIRES_AT = "2027-01-10"


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="Finca Stock", plan=Tenant.Plan.PROFESIONAL)


@pytest.fixture
def admin(tenant):
    return User.objects.create_user(
        email="admin@stockcons.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def operator(tenant):
    return User.objects.create_user(
        email="op@stockcons.co", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )


@pytest.fixture
def animal(tenant):
    return Animal.objects.create(
        tenant=tenant,
        code="ANI-001",
        name="Lola",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        location="Potrero 1",
        purchase_price=Decimal("1500000"),
    )


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _supply(tenant, quantity="10", **kwargs):
    defaults = dict(name=f"Insumo {uuid.uuid4().hex[:4]}", category="vacuna", unit="dosis")
    defaults.update(kwargs)
    return Supply.objects.create(tenant=tenant, quantity=Decimal(quantity), **defaults)


def _backdate(supply):
    """Deja el insumo como si el último pull ya lo hubiera entregado y devuelve
    el `last_sync` de ese pull."""
    Supply.objects.filter(pk=supply.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    return timezone.now() - timedelta(minutes=30)


def _pulled(user, since, supply):
    resp = _client(user).get(SYNC_URL, {"last_sync": since.isoformat(), "models": "supplies"})
    assert resp.status_code == 200, resp.content
    return next((row for row in resp.json()["supplies"] if row["id"] == str(supply.pk)), None)


def _push(user, **models):
    resp = _client(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _batch_line(supply, quantity):
    return {"name": supply.name, "quantity": quantity, "unit": "kg", "supply_id": str(supply.pk)}


def _vaccine_payload(animal, **overrides):
    payload = {
        "animal": str(animal.pk),
        "vaccine_name": "Aftosa",
        "applied_at": APPLIED_AT,
        "expires_at": EXPIRES_AT,
    }
    payload.update(overrides)
    return payload


def _vaccinate(user, animal, supply, quantity="3", **overrides):
    payload = _vaccine_payload(
        animal, supply_used=str(supply.pk), quantity_used=quantity, **overrides
    )
    resp = _client(user).post(VACCINES_URL, payload, format="json")
    assert resp.status_code == 201, resp.content
    return VaccineRecord.objects.get(pk=resp.data["id"])


# ── 1. El consumo llega por el pull ────────────────────────────────────────────


class TestConsumptionReachesThePull:
    def test_batch_created_over_rest(self, admin, tenant):
        sal = _supply(tenant, category="alimento", unit="kg")
        since = _backdate(sal)

        resp = _client(admin).post(
            BATCHES_URL,
            {
                "date": "2026-05-03",
                "product_type": "leche",
                "quantity": "100.00",
                "unit": "L",
                "supplies_used": [_batch_line(sal, 4)],
            },
            format="json",
        )

        assert resp.status_code == 201, resp.content
        pulled = _pulled(admin, since, sal)
        assert pulled is not None
        assert pulled["quantity"] == "6.000"
        # Consumo, no edición del insumo: la versión no se mueve.
        assert pulled["version"] == 1

    def test_vaccine_created_over_rest(self, admin, tenant, animal):
        vacuna = _supply(tenant)
        since = _backdate(vacuna)

        _vaccinate(admin, animal, vacuna, quantity="3")

        pulled = _pulled(admin, since, vacuna)
        assert pulled is not None
        assert pulled["quantity"] == "7.000"
        assert pulled["version"] == 1

    def test_batch_pushed_through_sync(self, admin, operator, tenant):
        sal = _supply(tenant, category="alimento", unit="kg")
        since = _backdate(sal)
        payload = {
            "id": str(uuid.uuid4()),
            "date": "2026-01-10",
            "product_type": "leche",
            "quantity": "10",
            "unit": "L",
            "supplies_used": [_batch_line(sal, 4)],
        }

        data = _push(operator, production_batches=[payload])

        assert data["accepted"] == [payload["id"]]
        # Otro dispositivo, con un pull anterior al consumo, lo recibe.
        pulled = _pulled(admin, since, sal)
        assert pulled is not None
        assert pulled["quantity"] == "6.000"
        assert pulled["version"] == 1

    def test_vaccine_pushed_through_sync(self, admin, operator, tenant, animal):
        vacuna = _supply(tenant)
        since = _backdate(vacuna)
        payload = _vaccine_payload(
            animal,
            id=str(uuid.uuid4()),
            applied_at="2026-01-10T10:00:00Z",
            supply_used=str(vacuna.pk),
            quantity_used="3",
        )

        data = _push(operator, vaccine_records=[payload])

        assert data["accepted"] == [payload["id"]]
        pulled = _pulled(admin, since, vacuna)
        assert pulled is not None
        assert pulled["quantity"] == "7.000"
        assert pulled["version"] == 1


# ── 2. Borrar una vacuna devuelve el stock ─────────────────────────────────────


class TestVaccineDeleteReturnsStock:
    def test_delete_returns_what_the_create_discounted(self, admin, tenant, animal):
        vacuna = _supply(tenant)
        record = _vaccinate(admin, animal, vacuna, quantity="3", code="VAC-001")
        since = _backdate(vacuna)

        resp = _client(admin).delete(f"{VACCINES_URL}{record.pk}/")

        assert resp.status_code == 204
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        # Reescribe el stock por REST, como `reverse`: sube la versión.
        assert vacuna.version == 2
        pulled = _pulled(admin, since, vacuna)
        assert pulled["quantity"] == "10.000"
        assert pulled["version"] == 2
        record.refresh_from_db()
        assert record.deleted_at is not None

        entrada = StockMovement.objects.get(supply=vacuna, tipo=StockMovement.Tipo.ENTRADA)
        assert entrada.reason == StockMovement.StockReason.VACUNA_REGISTRADA
        assert entrada.cantidad == Decimal("3")
        assert entrada.cantidad_anterior == Decimal("7")
        assert entrada.cantidad_nueva == Decimal("10")
        assert entrada.user == admin
        assert (
            entrada.nota == f"Devolución por borrado del registro de vacuna VAC-001 ({record.pk})"
        )

    def test_the_note_names_the_record_by_uuid_when_it_has_no_code(self, admin, tenant, animal):
        vacuna = _supply(tenant)
        record = _vaccinate(admin, animal, vacuna, quantity="2")

        _client(admin).delete(f"{VACCINES_URL}{record.pk}/")

        entrada = StockMovement.objects.get(supply=vacuna, tipo=StockMovement.Tipo.ENTRADA)
        assert entrada.nota == f"Devolución por borrado del registro de vacuna {record.pk}"

    def test_a_record_that_discounted_nothing_moves_no_stock(self, admin, tenant, animal):
        vacuna = _supply(tenant)
        resp = _client(admin).post(VACCINES_URL, _vaccine_payload(animal), format="json")
        assert resp.status_code == 201

        resp = _client(admin).delete(f"{VACCINES_URL}{resp.data['id']}/")

        assert resp.status_code == 204
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        assert vacuna.version == 1
        assert not StockMovement.objects.exists()

    def test_a_legacy_record_without_quantity_used_moves_no_stock(self, admin, tenant, animal):
        # Creado antes de `quantity_used`: se sabe el insumo, no lo descontado.
        vacuna = _supply(tenant)
        record = VaccineRecord.objects.create(
            tenant=tenant,
            animal=animal,
            vaccine_name="Aftosa",
            applied_at=datetime(2026, 1, 10, 15, 0, tzinfo=UTC),
            expires_at=date(2027, 1, 10),
            supply_used=vacuna,
        )

        resp = _client(admin).delete(f"{VACCINES_URL}{record.pk}/")

        assert resp.status_code == 204
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        assert not StockMovement.objects.exists()

    def test_a_deleted_supply_gets_nothing_back(self, admin, tenant, animal):
        vacuna = _supply(tenant)
        record = _vaccinate(admin, animal, vacuna, quantity="3")
        vacuna.refresh_from_db()
        vacuna.soft_delete()

        resp = _client(admin).delete(f"{VACCINES_URL}{record.pk}/")

        assert resp.status_code == 204
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")
        assert not StockMovement.objects.filter(tipo=StockMovement.Tipo.ENTRADA).exists()
        record.refresh_from_db()
        assert record.deleted_at is not None

    def test_a_unit_change_returns_the_same_amount_unconverted(self, admin, tenant, animal):
        vacuna = _supply(tenant, unit="ml")
        record = _vaccinate(admin, animal, vacuna, quantity="3")
        resp = _client(admin).patch(f"{SUPPLIES_URL}{vacuna.pk}/", {"unit": "L"}, format="json")
        assert resp.status_code == 200

        _client(admin).delete(f"{VACCINES_URL}{record.pk}/")

        vacuna.refresh_from_db()
        assert vacuna.unit == "L"
        assert vacuna.quantity == Decimal("10")

    def test_deleting_twice_returns_the_stock_once(self, admin, tenant, animal):
        vacuna = _supply(tenant)
        record = _vaccinate(admin, animal, vacuna, quantity="3")

        first = _client(admin).delete(f"{VACCINES_URL}{record.pk}/")
        second = _client(admin).delete(f"{VACCINES_URL}{record.pk}/")

        assert first.status_code == 204
        assert second.status_code == 404
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        assert StockMovement.objects.filter(tipo=StockMovement.Tipo.ENTRADA).count() == 1

    def test_a_record_deleted_meanwhile_is_not_found_and_returns_nothing(
        self, admin, tenant, animal
    ):
        # Dos DELETE simultáneos: el segundo carga la copia viva y, al bloquear
        # la fila, la encuentra ya borrada por el primero.
        vacuna = _supply(tenant)
        record = _vaccinate(admin, animal, vacuna, quantity="3")
        stale_copy = VaccineRecord.objects.get(pk=record.pk)
        delete_vaccine_record(tenant, record, admin)

        with pytest.raises(NotFound):
            delete_vaccine_record(tenant, stale_copy, admin)

        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        assert StockMovement.objects.filter(tipo=StockMovement.Tipo.ENTRADA).count() == 1

    def test_a_failure_keeps_the_record_and_the_stock(self, admin, tenant, animal):
        vacuna = _supply(tenant)
        record = _vaccinate(admin, animal, vacuna, quantity="3")

        with (
            patch("health.services.StockMovement.objects.create", side_effect=RuntimeError),
            pytest.raises(RuntimeError),
        ):
            delete_vaccine_record(tenant, record, admin)

        record.refresh_from_db()
        assert record.deleted_at is None
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")
        assert vacuna.version == 1

    def test_an_operator_cannot_delete_and_no_stock_moves(self, admin, operator, tenant, animal):
        vacuna = _supply(tenant)
        record = _vaccinate(admin, animal, vacuna, quantity="3")

        resp = _client(operator).delete(f"{VACCINES_URL}{record.pk}/")

        assert resp.status_code == 403
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")


# ── 3. bulk-delete de insumos: permiso y auditoría ─────────────────────────────


class TestSupplyBulkDelete:
    def test_operator_gets_403_like_the_single_delete(self, operator, tenant):
        s1, s2 = _supply(tenant), _supply(tenant)

        bulk = _client(operator).post(
            BULK_DELETE_URL, {"ids": [str(s1.pk), str(s2.pk)]}, format="json"
        )
        single = _client(operator).delete(f"{SUPPLIES_URL}{s1.pk}/")

        assert bulk.status_code == 403
        assert single.status_code == 403
        assert Supply.objects.filter(pk__in=[s1.pk, s2.pk], deleted_at__isnull=True).count() == 2

    def test_admin_bulk_delete_logs_one_audit_line_per_supply(self, admin, tenant):
        s1, s2 = _supply(tenant), _supply(tenant)

        with patch("inventory.views.log_action") as log:
            resp = _client(admin).post(
                BULK_DELETE_URL, {"ids": [str(s1.pk), str(s2.pk)]}, format="json"
            )

        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 2
        assert sorted(log.call_args_list, key=lambda c: str(c.args[3])) == sorted(
            [call(admin, "DELETE", "Supply", s1.pk), call(admin, "DELETE", "Supply", s2.pk)],
            key=lambda c: str(c.args[3]),
        )

    def test_a_rejected_bulk_delete_logs_nothing(self, admin, tenant):
        s1 = _supply(tenant)

        with patch("inventory.views.log_action") as log:
            resp = _client(admin).post(
                BULK_DELETE_URL, {"ids": [str(s1.pk), str(uuid.uuid4())]}, format="json"
            )

        assert resp.status_code == 400
        log.assert_not_called()


# ── 4. Un solo criterio de stock bajo ──────────────────────────────────────────


def _ids(resp):
    assert resp.status_code == 200, resp.content
    return {row["id"] for row in resp.data}


@pytest.mark.parametrize(
    "quantity,minimum,low",
    [("5", "10", True), ("10", "10", False), ("15", "10", False)],
    ids=["below", "at_minimum", "above"],
)
def test_flag_and_filters_agree_at_the_boundary(admin, tenant, quantity, minimum, low):
    supply = _supply(tenant, quantity=quantity, min_quantity=Decimal(minimum))
    client = _client(admin)

    flag = client.get(f"{SUPPLIES_URL}{supply.pk}/").data["is_low_stock"]
    in_low_stock = str(supply.pk) in _ids(client.get(SUPPLIES_URL, {"low_stock": "true"}))
    in_bajo = str(supply.pk) in _ids(client.get(SUPPLIES_URL, {"status": "bajo"}))
    in_ok = str(supply.pk) in _ids(client.get(SUPPLIES_URL, {"status": "ok"}))

    assert flag is low
    assert supply.is_low_stock is low
    assert Supply.objects.filter(Supply.low_stock_q(), pk=supply.pk).exists() is low
    assert in_low_stock is low
    assert in_bajo is low
    assert in_ok is not low


def test_every_supply_falls_in_exactly_one_status(admin, tenant):
    cases = {
        "sin_stock": ("0", "10"),
        "sin_stock_sin_minimo": ("0", "0"),
        "bajo": ("4", "10"),
        "en_el_minimo": ("10", "10"),
        "sobre_el_minimo": ("12", "10"),
        "sin_minimo": ("3", "0"),
    }
    supplies = {
        name: _supply(tenant, quantity=q, min_quantity=Decimal(m), name=name)
        for name, (q, m) in cases.items()
    }
    client = _client(admin)
    by_status = {
        status: _ids(client.get(SUPPLIES_URL, {"status": status}))
        for status in ("ok", "bajo", "critico")
    }

    for name, supply in supplies.items():
        matches = [s for s, ids in by_status.items() if str(supply.pk) in ids]
        assert len(matches) == 1, (name, matches)
    assert by_status["bajo"] == {str(supplies["bajo"].pk)}
    assert by_status["critico"] == {
        str(supplies["sin_stock"].pk),
        str(supplies["sin_stock_sin_minimo"].pk),
    }
