"""Residuales del push de `/sync/` (ronda 6).

- Borrar una vacuna por el push devuelve al insumo lo que su creación
  descontó, igual que el `DELETE` REST, en la misma transacción del borrado y
  una sola vez.
- Una `quantity` absoluta de un cliente anterior (sin `quantity_base`) no pisa
  el stock que el servidor movió después de la copia del cliente: si el
  registro trae `updated_at` y el del servidor es más reciente, la cantidad no
  se aplica y el registro vuelve en `conflicts` con la copia del servidor.
- Un rechazo de un modelo que el plan no abre no devuelve la copia del
  servidor en `rejected[].record`, igual que el pull no la entrega.
"""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool

pytestmark = pytest.mark.django_db

SYNC_URL = "/api/v1/sync/"
VACCINES_URL = "/api/v1/health/vaccines/"

# Fechas fijas en el pasado: nada de esto depende del día en que corre.
APPLIED_AT = "2026-01-10T10:00:00Z"
EXPIRES_AT = "2027-01-10"
DELETED_AT = "2026-02-01T12:00:00Z"

PLAN_MESSAGE = "Este módulo no está disponible en tu plan."
ROLE_MESSAGE = "Tu rol no te permite crear ni editar registros."


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="Finca Residual", plan=Tenant.Plan.PROFESIONAL)


def _user(tenant, role=User.Role.ADMIN):
    return User.objects.create_user(
        email=f"{role}-{uuid.uuid4().hex[:8]}@residual.test",
        password="pass1234",
        tenant=tenant,
        role=role,
    )


@pytest.fixture
def admin(tenant):
    return _user(tenant)


@pytest.fixture
def operator(tenant):
    return _user(tenant, User.Role.OPERATOR)


@pytest.fixture
def animal(tenant):
    return Animal.objects.create(
        tenant=tenant,
        code="ANI-R01",
        name="Lola",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        location="Potrero 1",
        purchase_price=Decimal("1500000"),
    )


@pytest.fixture
def vacuna(tenant):
    return Supply.objects.create(
        tenant=tenant, name="Aftosa", category="vacuna", unit="dosis", quantity=Decimal("10")
    )


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _push(user, **models):
    resp = _client(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _rejected(data, record_id):
    return next(item for item in data["rejected"] if item["id"] == str(record_id))


def _entradas(supply):
    return StockMovement.objects.filter(supply=supply, tipo=StockMovement.Tipo.ENTRADA)


# ── 1. Borrar una vacuna por el push devuelve el stock ────────────────────────


def _vaccine_record(animal, supply=None, quantity="3"):
    """El registro de vacunación que el cliente crea sin conexión."""
    record = {
        "id": str(uuid.uuid4()),
        "animal": str(animal.pk),
        "vaccine_name": "Aftosa",
        "applied_at": APPLIED_AT,
        "expires_at": EXPIRES_AT,
    }
    if supply is not None:
        record.update(supply_used=str(supply.pk), quantity_used=quantity)
    return record


def _pushed_vaccine(user, animal, supply=None, quantity="3"):
    record = _vaccine_record(animal, supply, quantity)
    data = _push(user, vaccine_records=[record])
    assert data["accepted"] == [record["id"]], data
    return record["id"]


def _deletion(record_id, version=1):
    """Lo que manda el outbox al borrar el registro sin conexión."""
    return {"id": str(record_id), "deleted_at": DELETED_AT, "version": version}


class TestVaccineDeleteThroughPushReturnsStock:
    def test_create_discounts_and_delete_returns(self, admin, operator, animal, vacuna):
        record_id = _pushed_vaccine(operator, animal, vacuna, quantity="3")
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")

        data = _push(admin, vaccine_records=[_deletion(record_id)])

        assert data["accepted"] == [record_id]
        assert data["conflicts"] == [] and data["rejected"] == []
        assert VaccineRecord.objects.get(pk=record_id).deleted_at is not None
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        # Como el DELETE REST: reescribe el stock, así que sube la versión.
        assert vacuna.version == 2
        entrada = _entradas(vacuna).get()
        assert entrada.reason == StockMovement.StockReason.VACUNA_REGISTRADA
        assert entrada.cantidad == Decimal("3")
        assert entrada.cantidad_anterior == Decimal("7")
        assert entrada.cantidad_nueva == Decimal("10")
        assert entrada.user == admin
        assert entrada.nota == f"Devolución por borrado del registro de vacuna {record_id}"

    def test_the_pull_delivers_the_returned_stock(self, admin, operator, animal, vacuna):
        record_id = _pushed_vaccine(operator, animal, vacuna, quantity="3")
        Supply.objects.filter(pk=vacuna.pk).update(updated_at=timezone.now() - timedelta(hours=1))
        since = timezone.now() - timedelta(minutes=30)

        _push(admin, vaccine_records=[_deletion(record_id)])

        resp = _client(operator).get(
            SYNC_URL, {"last_sync": since.isoformat(), "models": "supplies"}
        )
        pulled = next(row for row in resp.json()["supplies"] if row["id"] == str(vacuna.pk))
        assert pulled["quantity"] == "10.000"
        assert pulled["version"] == 2

    def test_deleting_twice_returns_once(self, admin, operator, animal, vacuna):
        record_id = _pushed_vaccine(operator, animal, vacuna, quantity="3")

        first = _push(admin, vaccine_records=[_deletion(record_id)])
        # La respuesta se perdió y el outbox reenvía el mismo borrado.
        second = _push(admin, vaccine_records=[_deletion(record_id)])

        assert first["accepted"] == [record_id]
        assert second["accepted"] == [record_id]
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        assert _entradas(vacuna).count() == 1

    def test_delete_by_push_then_by_rest_returns_once(self, admin, operator, animal, vacuna):
        record_id = _pushed_vaccine(operator, animal, vacuna, quantity="3")

        _push(admin, vaccine_records=[_deletion(record_id)])
        resp = _client(admin).delete(f"{VACCINES_URL}{record_id}/")

        assert resp.status_code == 404
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        assert _entradas(vacuna).count() == 1

    def test_a_record_without_supply_is_deleted_without_movement(
        self, admin, operator, animal, vacuna
    ):
        # Otra vacuna que la del insumo: una que se llame igual descuenta la
        # dosis de él al crearse (tests/test_vaccine_dose_stock.py).
        record = {**_vaccine_record(animal), "vaccine_name": "Brucelosis"}
        record_id = record["id"]
        assert _push(operator, vaccine_records=[record])["accepted"] == [record_id]

        data = _push(admin, vaccine_records=[_deletion(record_id)])

        assert data["accepted"] == [record_id]
        assert VaccineRecord.objects.get(pk=record_id).deleted_at is not None
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("10")
        assert vacuna.version == 1
        assert not StockMovement.objects.exists()

    def test_a_deleted_supply_gets_nothing_back(self, admin, operator, animal, vacuna):
        record_id = _pushed_vaccine(operator, animal, vacuna, quantity="3")
        vacuna.refresh_from_db()
        vacuna.soft_delete()

        data = _push(admin, vaccine_records=[_deletion(record_id)])

        assert data["accepted"] == [record_id]
        assert VaccineRecord.objects.get(pk=record_id).deleted_at is not None
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")
        assert not _entradas(vacuna).exists()

    def test_a_stale_delete_is_a_conflict_and_returns_nothing(
        self, admin, operator, animal, vacuna
    ):
        record_id = _pushed_vaccine(operator, animal, vacuna, quantity="3")
        VaccineRecord.objects.filter(pk=record_id).update(version=2)

        data = _push(admin, vaccine_records=[_deletion(record_id, version=1)])

        assert [c["id"] for c in data["conflicts"]] == [record_id]
        assert VaccineRecord.objects.get(pk=record_id).deleted_at is None
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")
        assert not _entradas(vacuna).exists()

    def test_a_failed_return_keeps_the_record_and_the_stock(self, admin, operator, animal, vacuna):
        record_id = _pushed_vaccine(operator, animal, vacuna, quantity="3")

        with patch("health.services.StockMovement.objects.create", side_effect=RuntimeError):
            data = _push(admin, vaccine_records=[_deletion(record_id)])

        # Error inesperado: en ninguna lista, el cliente lo reintenta.
        assert data["accepted"] == [] and data["conflicts"] == [] and data["rejected"] == []
        assert VaccineRecord.objects.get(pk=record_id).deleted_at is None
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")
        assert vacuna.version == 1


# ── 2. Stock absoluto de un cliente anterior ──────────────────────────────────


def _pulled_row(user, supply):
    """La copia que el cliente bajó: el pull la trae con su `updated_at`. La
    fila se deja una hora atrás para que cualquier movimiento posterior la deje
    estrictamente más vieja."""
    Supply.objects.filter(pk=supply.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    resp = _client(user).get(SYNC_URL, {"models": "supplies"})
    assert resp.status_code == 200, resp.content
    return next(row for row in resp.json()["supplies"] if row["id"] == str(supply.pk))


def _consume_over_rest(user, animal, supply, quantity="3"):
    """Otro dispositivo, en línea, gasta el insumo: el stock y `updated_at` se
    mueven, `version` no."""
    resp = _client(user).post(
        VACCINES_URL,
        {
            "animal": str(animal.pk),
            "vaccine_name": "Aftosa",
            "applied_at": APPLIED_AT,
            "expires_at": EXPIRES_AT,
            "supply_used": str(supply.pk),
            "quantity_used": quantity,
        },
        format="json",
    )
    assert resp.status_code == 201, resp.content
    supply.refresh_from_db()
    assert supply.version == 1


def _ajustes(supply):
    return StockMovement.objects.filter(
        supply=supply, reason=StockMovement.StockReason.AJUSTE_MANUAL
    )


class TestAbsoluteStockFromOlderClients:
    def test_an_absolute_quantity_older_than_the_server_is_a_conflict(
        self, admin, operator, animal, vacuna
    ):
        row = _pulled_row(operator, vacuna)
        _consume_over_rest(admin, animal, vacuna, quantity="3")  # 10 -> 7
        # El cliente anterior sumó 2 sin conexión sobre su copia de 10 y
        # cambió el mínimo: manda la fila entera con la cantidad absoluta.
        record = {**row, "quantity": "12.00", "min_quantity": "5.00"}

        data = _push(operator, supplies=[record])

        assert data["accepted"] == []
        assert data["rejected"] == []
        [copy] = data["conflicts"]
        assert copy["id"] == str(vacuna.pk)
        assert copy["quantity"] == "7.000"
        # El resto del update no choca con nada y se guarda.
        assert copy["min_quantity"] == "5.000"
        assert copy["version"] == 2
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("7")
        assert vacuna.min_quantity == Decimal("5")
        assert not _ajustes(vacuna).exists()

    @pytest.mark.parametrize("ahead", [timedelta(0), timedelta(minutes=5)])
    def test_an_absolute_quantity_not_older_than_the_server_applies(
        self, admin, operator, vacuna, ahead
    ):
        row = _pulled_row(operator, vacuna)
        vacuna.refresh_from_db()
        seen = (vacuna.updated_at + ahead).isoformat()

        data = _push(operator, supplies=[{**row, "quantity": "12.00", "updated_at": seen}])

        assert data["accepted"] == [str(vacuna.pk)]
        assert data["conflicts"] == []
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("12")
        ajuste = _ajustes(vacuna).get()
        assert (ajuste.tipo, ajuste.cantidad) == (StockMovement.Tipo.ENTRADA, Decimal("2"))

    @pytest.mark.parametrize("updated_at", [None, "ayer"], ids=["sin", "no-es-fecha"])
    def test_without_a_usable_updated_at_it_applies_as_before(
        self, admin, operator, animal, vacuna, updated_at
    ):
        _consume_over_rest(admin, animal, vacuna, quantity="3")  # 10 -> 7
        record = {"id": str(vacuna.pk), "quantity": "12", "version": 1}
        if updated_at is not None:
            record["updated_at"] = updated_at

        data = _push(operator, supplies=[record])

        assert data["accepted"] == [str(vacuna.pk)]
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("12")

    def test_a_relative_adjustment_still_adds_up_over_an_older_copy(
        self, admin, operator, animal, vacuna
    ):
        row = _pulled_row(operator, vacuna)
        _consume_over_rest(admin, animal, vacuna, quantity="3")  # 10 -> 7
        record = {
            **row,
            "quantity": "12.00",
            "quantity_base": "10.00",
            "adjustment_id": str(uuid.uuid4()),
        }

        data = _push(operator, supplies=[record])

        assert data["accepted"] == [str(vacuna.pk)]
        vacuna.refresh_from_db()
        assert vacuna.quantity == Decimal("9")


# ── 3. Sin copia del servidor en un rechazo de un modelo fuera del plan ───────


@pytest.fixture
def semilla():
    return Tenant.objects.create(name="Finca Semilla", plan=Tenant.Plan.SEMILLA)


class TestNoServerCopyOutsideThePlan:
    def test_an_edit_of_a_tool_in_semilla_comes_back_without_copy(self, semilla):
        admin = _user(semilla)
        tool = Tool.objects.create(tenant=semilla, name="Pala")

        data = _push(admin, tools=[{"id": str(tool.pk), "name": "Cambiada", "version": 1}])

        rejected = _rejected(data, tool.pk)
        assert rejected["detail"] == PLAN_MESSAGE
        assert rejected["record"] is None
        tool.refresh_from_db()
        assert tool.name == "Pala"

    def test_a_delete_of_a_tool_in_semilla_comes_back_without_copy(self, semilla):
        admin = _user(semilla)
        tool = Tool.objects.create(tenant=semilla, name="Pala")

        data = _push(admin, tools=[{"id": str(tool.pk), "deleted_at": DELETED_AT, "version": 1}])

        rejected = _rejected(data, tool.pk)
        assert rejected["detail"] == PLAN_MESSAGE
        assert rejected["record"] is None
        tool.refresh_from_db()
        assert tool.deleted_at is None

    def test_a_role_refusal_outside_the_plan_has_no_copy_either(self, semilla):
        reader = _user(semilla, User.Role.READONLY)
        tool = Tool.objects.create(tenant=semilla, name="Pala")

        data = _push(reader, tools=[{"id": str(tool.pk), "name": "Cambiada", "version": 1}])

        rejected = _rejected(data, tool.pk)
        assert rejected["detail"] == ROLE_MESSAGE
        assert rejected["record"] is None

    def test_within_the_plan_the_copy_still_comes_back(self, tenant):
        reader = _user(tenant, User.Role.READONLY)
        tool = Tool.objects.create(tenant=tenant, name="Pala")

        data = _push(reader, tools=[{"id": str(tool.pk), "name": "Cambiada", "version": 1}])

        rejected = _rejected(data, tool.pk)
        assert rejected["detail"] == ROLE_MESSAGE
        assert rejected["record"]["name"] == "Pala"
