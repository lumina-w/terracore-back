"""La dosis de una vacunación la descuenta el servidor, no el navegador.

Al crear un `VaccineRecord` (REST o push de `/sync/`) el servidor descuenta la
dosis aplicada del insumo de categoría Vacuna que se llama como la vacuna, en la
misma transacción del alta, y lo deja escrito en el registro (`dose_supply`,
`dose_quantity_used`). Borrar el registro (REST o `/sync/`) lo devuelve.

- Nunca dos veces el mismo insumo por un registro: si el que coincide es
  `supply_used`, solo vale el descuento explícito.
- Sin stock para la dosis, el registro se guarda igual, no se descuenta nada y
  la respuesta lo dice (`dose_decreased.discounted = false`, `warnings` en el push).
- Repetir una escritura no mueve nada dos veces; un registro rechazado, nada.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from health.models import VaccineRecord
from health.services import match_dose_supply
from inventory.models import StockMovement, Supply
from notifications.models import Notification

pytestmark = pytest.mark.django_db

VACCINES_URL = "/api/v1/health/vaccines/"
IMPORT_URL = f"{VACCINES_URL}import/"
SYNC_URL = "/api/v1/sync/"

# Fechas fijas en el pasado: nada de esto depende del día en que corre.
APPLIED_AT = "2026-01-10T10:00:00-05:00"
EXPIRES_AT = "2027-01-10"
DELETED_AT = "2026-02-01T12:00:00Z"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.fixture
def world():
    """Un tenant con dos sedes, un admin, un operario acotado a la sede A y un
    animal en la sede A."""
    tenant = Tenant.objects.create(name="Finca Dosis", plan=Tenant.Plan.ENTERPRISE)
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    admin = User.objects.create_user(
        email="admin@dosis.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    scoped = User.objects.create_user(
        email="scoped@dosis.co", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    animal = Animal.objects.create(
        tenant=tenant,
        facility=a,
        code="ANI-1",
        name="Lola",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450"),
        location="Potrero 1",
        purchase_price=Decimal("0"),
    )
    return {"tenant": tenant, "a": a, "b": b, "admin": admin, "scoped": scoped, "animal": animal}


def _supply(world, name="Aftosa", quantity="10", facility="a", category="vacuna", **extra):
    return Supply.objects.create(
        tenant=world["tenant"],
        facility=world[facility] if facility else None,
        name=name,
        category=category,
        quantity=Decimal(quantity),
        min_quantity=0,
        unit=extra.pop("unit", "ml"),
        **extra,
    )


def _body(world, **overrides):
    body = {
        "animal": str(world["animal"].pk),
        "vaccine_name": "Aftosa",
        "applied_at": APPLIED_AT,
        "expires_at": EXPIRES_AT,
        "dose": "2",
        "unit": "ml",
    }
    body.update(overrides)
    return body


def _create(world, user=None, **overrides):
    resp = _client(user or world["admin"]).post(
        VACCINES_URL, _body(world, **overrides), format="json"
    )
    assert resp.status_code == 201, resp.content
    return resp


def _push(user, **models):
    resp = _client(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _queued(world, **overrides):
    """El registro que el cliente crea sin conexión y manda por el outbox."""
    return {"id": str(uuid.uuid4()), "version": 1, **_body(world, **overrides)}


def _deletion(record_id, version=1):
    return {"id": str(record_id), "deleted_at": DELETED_AT, "version": version}


def _stock(supply):
    supply.refresh_from_db()
    return supply.quantity


def _movements(supply, tipo=None):
    qs = StockMovement.objects.filter(supply=supply).order_by("created_at")
    return list(qs.filter(tipo=tipo) if tipo else qs)


# ── Alta por REST ─────────────────────────────────────────────────────────────


class TestRestCreate:
    def test_the_dose_is_discounted_from_the_vaccine_supply(self, world):
        vacuna = _supply(world, unit="ml")
        before = vacuna.updated_at

        resp = _create(world, code="VAC-001")

        assert resp.data["dose_decreased"] == {
            "supply_id": str(vacuna.pk),
            "supply_name": "Aftosa",
            "discounted": True,
            "quantity_decreased": 2.0,
            "remaining": 8.0,
            "unit": "ml",
        }
        assert "supply_decreased" not in resp.data
        assert resp.data["dose_supply"] == vacuna.pk
        assert resp.data["dose_quantity_used"] == "2.000"
        assert _stock(vacuna) == Decimal("8")
        # Consumo: mueve `updated_at` para el pull, no la versión del insumo.
        assert vacuna.version == 1
        assert vacuna.updated_at > before

        record = VaccineRecord.objects.get(pk=resp.data["id"])
        assert record.dose_supply_id == vacuna.pk
        assert record.dose_quantity_used == Decimal("2")
        (salida,) = _movements(vacuna)
        assert salida.tipo == StockMovement.Tipo.SALIDA
        assert salida.reason == StockMovement.StockReason.VACUNA_REGISTRADA
        assert salida.cantidad == Decimal("2")
        assert salida.cantidad_anterior == Decimal("10")
        assert salida.cantidad_nueva == Decimal("8")
        # Un consumo no es un gasto nuevo en Finanzas.
        assert salida.unit_cost is None
        assert salida.user == world["admin"]
        assert salida.nota == f"Dosis del registro de vacuna VAC-001 ({record.pk})"

    def test_the_create_leaves_no_updated_activity(self, world):
        _supply(world)

        _create(world)

        types = set(Notification.objects.values_list("type", flat=True))
        assert Notification.Type.VACCINE_CREATED in types
        assert Notification.Type.VACCINE_UPDATED not in types

    def test_a_decimal_dose_is_discounted_exactly(self, world):
        vacuna = _supply(world, quantity="1.000")

        resp = _create(world, dose="0.125")

        assert _stock(vacuna) == Decimal("0.875")
        assert resp.data["dose_quantity_used"] == "0.125"

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"name": "Brucelosis"},
            {"name": "aftosa"},
            {"name": "Aftosa ", "category": "vacuna"},
            {"category": "medicamento"},
            {"deleted_at": datetime(2026, 1, 1, tzinfo=UTC)},
        ],
    )
    def test_no_matching_supply_moves_nothing(self, world, kwargs):
        other = _supply(world, **kwargs)

        resp = _create(world)

        assert "dose_decreased" not in resp.data
        assert resp.data["dose_supply"] is None
        assert resp.data["dose_quantity_used"] is None
        assert _stock(other) == Decimal("10")
        assert not StockMovement.objects.exists()

    def test_the_same_supply_is_never_discounted_twice(self, world):
        vacuna = _supply(world)

        resp = _create(world, supply_used=str(vacuna.pk), quantity_used="3")

        assert resp.data["supply_decreased"]["quantity_decreased"] == 3.0
        assert resp.data["dose_decreased"] == {
            "supply_id": str(vacuna.pk),
            "supply_name": "Aftosa",
            "discounted": False,
            "reason": "same_supply",
        }
        assert resp.data["dose_supply"] is None
        assert _stock(vacuna) == Decimal("7")
        assert len(_movements(vacuna)) == 1

    def test_an_explicit_supply_and_the_dose_are_two_discounts(self, world):
        vacuna = _supply(world)
        jeringas = _supply(world, name="Jeringa", category="medicamento", unit="und")

        resp = _create(world, supply_used=str(jeringas.pk), quantity_used="1")

        assert resp.data["supply_decreased"]["supply_id"] == str(jeringas.pk)
        assert resp.data["dose_decreased"]["supply_id"] == str(vacuna.pk)
        assert resp.data["dose_decreased"]["discounted"] is True
        assert _stock(jeringas) == Decimal("9")
        assert _stock(vacuna) == Decimal("8")

    def test_without_stock_the_record_is_saved_and_nothing_is_discounted(self, world):
        vacuna = _supply(world, quantity="1.5")

        resp = _create(world)

        assert resp.data["dose_decreased"] == {
            "supply_id": str(vacuna.pk),
            "supply_name": "Aftosa",
            "discounted": False,
            "reason": "insufficient_stock",
            "available": 1.5,
            "requested": 2.0,
            "unit": "ml",
        }
        assert VaccineRecord.objects.filter(pk=resp.data["id"], deleted_at__isnull=True).exists()
        assert resp.data["dose_supply"] is None
        assert resp.data["dose_quantity_used"] is None
        assert _stock(vacuna) == Decimal("1.5")
        assert not StockMovement.objects.exists()

    def test_a_refused_explicit_supply_blocks_the_record_and_the_dose(self, world):
        vacuna = _supply(world)
        jeringas = _supply(world, name="Jeringa", category="medicamento", quantity="0")

        resp = _client(world["admin"]).post(
            VACCINES_URL,
            _body(world, supply_used=str(jeringas.pk), quantity_used="1"),
            format="json",
        )

        assert resp.status_code == 400
        assert "quantity_used" in resp.json()["errors"]
        assert not VaccineRecord.objects.exists()
        assert _stock(vacuna) == Decimal("10")
        assert not StockMovement.objects.exists()

    def test_the_client_cannot_set_what_was_discounted(self, world):
        vacuna = _supply(world, name="Otra")

        resp = _create(world, dose_supply=str(vacuna.pk), dose_quantity_used="5")

        assert resp.data["dose_supply"] is None
        assert resp.data["dose_quantity_used"] is None
        assert _stock(vacuna) == Decimal("10")

    def test_the_csv_import_never_discounts_the_dose(self, world):
        vacuna = _supply(world)
        row = {
            "animal_code": "ANI-1",
            "vaccine_name": "Aftosa",
            "applied_at": "2026-01-10",
            "expires_at": EXPIRES_AT,
            "dose": "2",
            "unit": "ml",
            "result": "exitoso",
        }

        resp = _client(world["admin"]).post(IMPORT_URL, {"records": [row]}, format="json")

        assert resp.status_code == 201, resp.content
        assert _stock(vacuna) == Decimal("10")
        assert VaccineRecord.objects.get().dose_supply_id is None


# ── Qué insumo coincide ───────────────────────────────────────────────────────


class TestMatch:
    def test_the_facility_of_the_animal_wins(self, world):
        other = _supply(world, facility="b", code="IN-001")
        own = _supply(world, facility="a", code="IN-999")

        resp = _create(world)

        assert resp.data["dose_decreased"]["supply_id"] == str(own.pk)
        assert _stock(own) == Decimal("8")
        assert _stock(other) == Decimal("10")

    def test_out_of_the_animal_facility_the_lowest_code_wins(self, world):
        second = _supply(world, facility="b", code="IN-200")
        first = _supply(world, facility=None, code="IN-100")

        resp = _create(world)

        assert resp.data["dose_decreased"]["supply_id"] == str(first.pk)
        assert _stock(second) == Decimal("10")

    def test_two_in_the_same_facility_resolve_by_code_then_id(self, world):
        from facilities.models import Facility

        world["c"] = Facility.objects.create(tenant=world["tenant"], name="Sede C")
        supplies = [
            _supply(world, facility="b", code="IN-5"),
            _supply(world, facility=None, code="IN-5"),
            _supply(world, facility="c", code="IN-5"),
        ]
        lowest = min(supplies, key=lambda s: str(s.pk))
        record = VaccineRecord(
            tenant=world["tenant"], animal=world["animal"], vaccine_name="Aftosa"
        )

        assert match_dose_supply(world["tenant"], record, world["admin"]) == lowest

    def test_stock_does_not_decide_the_match(self, world):
        empty = _supply(world, facility="a", quantity="0")
        full = _supply(world, facility="b", quantity="50")

        resp = _create(world)

        assert resp.data["dose_decreased"]["supply_id"] == str(empty.pk)
        assert resp.data["dose_decreased"]["discounted"] is False
        assert _stock(full) == Decimal("50")

    def test_a_scoped_user_only_discounts_a_permitted_facility(self, world):
        other = _supply(world, facility="b")
        loose = _supply(world, facility=None)

        resp = _create(world, user=world["scoped"])

        assert "dose_decreased" not in resp.data
        assert _stock(other) == Decimal("10")
        assert _stock(loose) == Decimal("10")

    def test_a_scoped_user_discounts_the_supply_of_their_facility(self, world):
        _supply(world, facility="b", code="IN-001")
        own = _supply(world, facility="a", code="IN-002")

        resp = _create(world, user=world["scoped"])

        assert resp.data["dose_decreased"]["supply_id"] == str(own.pk)
        assert _stock(own) == Decimal("8")

    def test_another_tenant_supply_never_matches(self, world):
        other = Tenant.objects.create(name="Otra Finca")
        foreign = Supply.objects.create(
            tenant=other, name="Aftosa", category="vacuna", quantity=Decimal("10"), unit="ml"
        )

        resp = _create(world)

        assert "dose_decreased" not in resp.data
        assert _stock(foreign) == Decimal("10")


# ── Editar no mueve el stock ──────────────────────────────────────────────────


class TestEdit:
    def test_editing_the_dose_or_the_name_moves_no_stock(self, world):
        vacuna = _supply(world)
        other = _supply(world, name="Brucelosis")
        record_id = _create(world).data["id"]

        resp = _client(world["admin"]).patch(
            f"{VACCINES_URL}{record_id}/",
            {"dose": "5", "vaccine_name": "Brucelosis"},
            format="json",
        )

        assert resp.status_code == 200, resp.content
        assert resp.data["dose_supply"] == vacuna.pk
        assert resp.data["dose_quantity_used"] == "2.000"
        assert _stock(vacuna) == Decimal("8")
        assert _stock(other) == Decimal("10")
        assert len(_movements(vacuna)) == 1

    def test_an_edit_cannot_rewrite_what_was_discounted(self, world):
        vacuna = _supply(world)
        record_id = _create(world).data["id"]

        resp = _client(world["admin"]).patch(
            f"{VACCINES_URL}{record_id}/",
            {"dose_supply": None, "dose_quantity_used": "9"},
            format="json",
        )

        assert resp.status_code == 200
        assert resp.data["dose_supply"] == vacuna.pk
        assert resp.data["dose_quantity_used"] == "2.000"

    def test_the_delete_returns_what_the_create_discounted_not_the_edited_dose(self, world):
        vacuna = _supply(world)
        record_id = _create(world).data["id"]
        _client(world["admin"]).patch(f"{VACCINES_URL}{record_id}/", {"dose": "5"}, format="json")

        resp = _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")

        assert resp.status_code == 204
        assert _stock(vacuna) == Decimal("10")


# ── Borrar por REST devuelve la dosis ─────────────────────────────────────────


class TestRestDelete:
    def test_delete_returns_the_dose(self, world):
        vacuna = _supply(world)
        record_id = _create(world, code="VAC-001").data["id"]

        resp = _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")

        assert resp.status_code == 204
        assert _stock(vacuna) == Decimal("10")
        # Como la devolución de `supply_used`: reescribe el stock y sube la versión.
        assert vacuna.version == 2
        (entrada,) = _movements(vacuna, StockMovement.Tipo.ENTRADA)
        assert entrada.reason == StockMovement.StockReason.VACUNA_REGISTRADA
        assert entrada.cantidad == Decimal("2")
        assert entrada.cantidad_anterior == Decimal("8")
        assert entrada.cantidad_nueva == Decimal("10")
        assert entrada.unit_cost is None
        assert entrada.nota == (
            f"Devolución de la dosis por borrado del registro de vacuna VAC-001 ({record_id})"
        )

    def test_delete_returns_both_discounts_to_their_own_supply(self, world):
        vacuna = _supply(world)
        jeringas = _supply(world, name="Jeringa", category="medicamento")
        record_id = _create(world, supply_used=str(jeringas.pk), quantity_used="3").data["id"]

        _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")

        assert _stock(vacuna) == Decimal("10")
        assert _stock(jeringas) == Decimal("10")
        assert len(_movements(vacuna, StockMovement.Tipo.ENTRADA)) == 1
        assert len(_movements(jeringas, StockMovement.Tipo.ENTRADA)) == 1

    def test_deleting_twice_returns_the_dose_once(self, world):
        vacuna = _supply(world)
        record_id = _create(world).data["id"]

        first = _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")
        second = _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")

        assert (first.status_code, second.status_code) == (204, 404)
        assert _stock(vacuna) == Decimal("10")
        assert len(_movements(vacuna, StockMovement.Tipo.ENTRADA)) == 1

    def test_a_dose_that_was_not_discounted_returns_nothing(self, world):
        vacuna = _supply(world, quantity="1")
        record_id = _create(world).data["id"]

        _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")

        assert _stock(vacuna) == Decimal("1")
        assert vacuna.version == 1
        assert not StockMovement.objects.exists()

    def test_a_record_from_before_the_fields_returns_nothing(self, world):
        # La dosis de un registro anterior la descontó el navegador: el registro
        # no dice de dónde ni cuánto, así que el borrado no inventa una devolución.
        vacuna = _supply(world, quantity="8")
        record = VaccineRecord.objects.create(
            tenant=world["tenant"],
            animal=world["animal"],
            vaccine_name="Aftosa",
            applied_at=datetime(2026, 1, 10, 15, 0, tzinfo=UTC),
            expires_at=date(2027, 1, 10),
            dose=Decimal("2"),
        )

        resp = _client(world["admin"]).delete(f"{VACCINES_URL}{record.pk}/")

        assert resp.status_code == 204
        assert _stock(vacuna) == Decimal("8")
        assert not StockMovement.objects.exists()

    def test_a_deleted_supply_gets_nothing_back(self, world):
        vacuna = _supply(world)
        record_id = _create(world).data["id"]
        vacuna.refresh_from_db()
        vacuna.soft_delete()

        resp = _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")

        assert resp.status_code == 204
        assert _stock(vacuna) == Decimal("8")
        assert not _movements(vacuna, StockMovement.Tipo.ENTRADA)


# ── Por /sync/ ────────────────────────────────────────────────────────────────


class TestSyncPush:
    def test_a_pushed_creation_discounts_the_dose(self, world):
        vacuna = _supply(world)
        record = _queued(world)

        data = _push(world["scoped"], vaccine_records=[record])

        assert data["accepted"] == [record["id"]]
        assert data["warnings"] == []
        assert _stock(vacuna) == Decimal("8")
        saved = VaccineRecord.objects.get(pk=record["id"])
        assert saved.dose_supply_id == vacuna.pk
        assert saved.dose_quantity_used == Decimal("2")
        (salida,) = _movements(vacuna)
        assert salida.reason == StockMovement.StockReason.VACUNA_REGISTRADA
        assert salida.unit_cost is None
        assert salida.user == world["scoped"]

    def test_the_pull_delivers_what_was_discounted(self, world):
        vacuna = _supply(world)
        record = _queued(world)
        _push(world["admin"], vaccine_records=[record])

        resp = _client(world["admin"]).get(SYNC_URL, {"models": "vaccine_records,supplies"})

        body = resp.json()
        (row,) = body["vaccine_records"]
        assert row["dose_supply"] == str(vacuna.pk)
        assert row["dose_quantity_used"] == "2.000"
        (supply_row,) = body["supplies"]
        assert supply_row["quantity"] == "8.000"

    def test_replaying_the_push_moves_nothing_twice(self, world):
        vacuna = _supply(world)
        jeringas = _supply(world, name="Jeringa", category="medicamento")
        record = _queued(world, supply_used=str(jeringas.pk), quantity_used="1")

        first = _push(world["admin"], vaccine_records=[record])
        # La respuesta se perdió: el outbox reenvía el mismo push entero.
        second = _push(world["admin"], vaccine_records=[record])

        assert first["accepted"] == [record["id"]]
        assert second["rejected"] == []
        assert _stock(vacuna) == Decimal("8")
        assert _stock(jeringas) == Decimal("9")
        assert len(_movements(vacuna)) == 1
        assert len(_movements(jeringas)) == 1
        assert VaccineRecord.objects.count() == 1

    def test_the_same_supply_is_never_discounted_twice(self, world):
        vacuna = _supply(world)
        record = _queued(world, supply_used=str(vacuna.pk), quantity_used="3")

        data = _push(world["admin"], vaccine_records=[record])

        assert data["accepted"] == [record["id"]]
        assert data["warnings"] == []
        assert _stock(vacuna) == Decimal("7")
        assert VaccineRecord.objects.get(pk=record["id"]).dose_supply_id is None

    def test_without_stock_the_record_is_accepted_with_a_warning(self, world):
        vacuna = _supply(world, quantity="1")
        record = _queued(world)

        data = _push(world["admin"], vaccine_records=[record])

        assert data["accepted"] == [record["id"]]
        assert data["rejected"] == []
        (warning,) = data["warnings"]
        assert warning["model"] == "vaccine_records"
        assert warning["id"] == record["id"]
        assert warning["code"] == "dose_not_discounted"
        assert warning["detail"] == (
            "La vacunación se registró, pero la dosis no se descontó de 'Aftosa': "
            "tienes 1 ml y la dosis usa 2 ml. Ajusta el stock en Insumos."
        )
        assert warning["dose_decreased"]["reason"] == "insufficient_stock"
        assert _stock(vacuna) == Decimal("1")
        assert not StockMovement.objects.exists()
        assert VaccineRecord.objects.get(pk=record["id"]).dose_supply_id is None

    def test_a_rejected_record_moves_nothing_and_warns_of_nothing(self, world):
        vacuna = _supply(world, quantity="1")
        jeringas = _supply(world, name="Jeringa", category="medicamento", quantity="0")
        no_stock = _queued(world, supply_used=str(jeringas.pk), quantity_used="1")
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        future = _queued(world, applied_at=tomorrow, expires_at=tomorrow)

        data = _push(world["admin"], vaccine_records=[no_stock, future])

        assert data["accepted"] == []
        assert {item["id"] for item in data["rejected"]} == {no_stock["id"], future["id"]}
        assert data["warnings"] == []
        assert not VaccineRecord.objects.exists()
        assert _stock(vacuna) == Decimal("1")
        assert not StockMovement.objects.exists()

    def test_a_supply_created_in_the_same_push_is_discounted(self, world):
        supply = {
            "id": str(uuid.uuid4()),
            "version": 1,
            "name": "Aftosa",
            "category": "vacuna",
            "quantity": "10",
            "unit": "ml",
            "facility": str(world["a"].pk),
        }
        record = _queued(world)

        data = _push(world["admin"], supplies=[supply], vaccine_records=[record])

        assert set(data["accepted"]) == {supply["id"], record["id"]}
        assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("8")

    def test_an_offline_import_row_never_discounts_the_dose(self, world):
        vacuna = _supply(world)
        record = _queued(world, skip_dose_discount=True)

        data = _push(world["admin"], vaccine_records=[record])

        assert data["accepted"] == [record["id"]]
        assert data["warnings"] == []
        assert _stock(vacuna) == Decimal("10")
        assert VaccineRecord.objects.get(pk=record["id"]).dose_supply_id is None
        assert not StockMovement.objects.exists()

    def test_a_pushed_edit_moves_no_stock(self, world):
        vacuna = _supply(world)
        record = _queued(world)
        _push(world["admin"], vaccine_records=[record])

        data = _push(world["admin"], vaccine_records=[{**record, "dose": "5", "version": 1}])

        assert data["accepted"] == [record["id"]]
        assert _stock(vacuna) == Decimal("8")
        saved = VaccineRecord.objects.get(pk=record["id"])
        assert saved.dose == Decimal("5")
        assert saved.dose_quantity_used == Decimal("2")

    def test_a_pushed_delete_returns_the_dose_once(self, world):
        vacuna = _supply(world)
        record = _queued(world)
        _push(world["scoped"], vaccine_records=[record])

        first = _push(world["admin"], vaccine_records=[_deletion(record["id"])])
        second = _push(world["admin"], vaccine_records=[_deletion(record["id"])])

        assert first["accepted"] == [record["id"]]
        assert second["accepted"] == [record["id"]]
        assert _stock(vacuna) == Decimal("10")
        (entrada,) = _movements(vacuna, StockMovement.Tipo.ENTRADA)
        assert entrada.cantidad == Decimal("2")
        assert entrada.nota == (
            f"Devolución de la dosis por borrado del registro de vacuna {record['id']}"
        )

    def test_a_delete_by_push_then_by_rest_returns_once(self, world):
        vacuna = _supply(world)
        record_id = _create(world).data["id"]

        _push(world["admin"], vaccine_records=[_deletion(record_id)])
        resp = _client(world["admin"]).delete(f"{VACCINES_URL}{record_id}/")

        assert resp.status_code == 404
        assert _stock(vacuna) == Decimal("10")
        assert len(_movements(vacuna, StockMovement.Tipo.ENTRADA)) == 1

    def test_created_and_deleted_offline_moves_nothing(self, world):
        vacuna = _supply(world)
        record = _queued(world)

        data = _push(world["admin"], vaccine_records=[{**record, "deleted_at": DELETED_AT}])

        assert data["accepted"] == [record["id"]]
        assert _stock(vacuna) == Decimal("10")
        assert not VaccineRecord.objects.exists()
