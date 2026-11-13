"""Un push de `/sync/` reenviado, y el orden entre modelos dentro de un push.

El cliente manda una entrada por registro, agrupadas por modelo, con el estado
final de lo que editó sin conexión (no la lista de operaciones) y la `version`
que tenía el registro. Si la respuesta de un push se pierde, su outbox queda
intacto y el intento siguiente manda lo mismo: un alta que el servidor ya
guardó vuelve a llegar, y como su id ya existe entra como update.

Aquí se fija qué pasa en el servidor con ese segundo intento (nada se escribe
ni se descuenta dos veces) y con las secuencias cuyo resultado depende del
orden en que se aplican los modelos.

La última sección ("Huecos conocidos") reproduce lo que hoy no se cumple y no
tiene arreglo contenido en el backend: cada test afirma el resultado correcto y
va marcado `xfail(strict=True)` con lo que le falta, así que la suite sigue
verde y el test avisa (XPASS) el día que alguien lo arregle.
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility
from finance.models import LossRecord, Purchase, PurchaseItem, Supplier
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool
from production.models import ProductionBatch

pytestmark = pytest.mark.django_db

SYNC_URL = "/api/v1/sync/"

# Fechas fijas en el pasado: nada de esto depende del día en que corre.
BATCH_DATE = "2026-01-10"
APPLIED_AT = "2026-01-10T10:00:00Z"
EXPIRES_AT = "2027-01-10"

_MODELS = (
    Facility,
    Animal,
    Crop,
    Supply,
    Tool,
    Supplier,
    ProductionBatch,
    VaccineRecord,
    Purchase,
    PurchaseItem,
    LossRecord,
)


@pytest.fixture
def tenant():
    # Enterprise abre los diez modelos de `/sync/`.
    return Tenant.objects.create(name="Finca Reenvío", plan=Tenant.Plan.ENTERPRISE)


@pytest.fixture
def admin(tenant):
    return User.objects.create_user(
        email="admin@reenvio.test", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def facility(tenant):
    return Facility.objects.create(tenant=tenant, name="Sede Central")


@pytest.fixture
def animal(tenant, facility):
    return Animal.objects.create(
        tenant=tenant,
        facility=facility,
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
def sal(tenant, facility):
    """Un insumo que ya estaba en el servidor, con 10 en stock."""
    return Supply.objects.create(
        tenant=tenant,
        facility=facility,
        code="INS-SAL",
        name="Sal",
        category="alimento",
        unit="kg",
        quantity=Decimal("10"),
        unit_cost=Decimal("1000"),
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


# ── Lo que manda el outbox: el registro entero en un alta ─────────────────────


def _new_supply(facility, quantity="10", **overrides):
    record = {
        "id": str(uuid.uuid4()),
        "code": f"INS-{uuid.uuid4().hex[:6]}",
        "name": "Concentrado",
        "category": "alimento",
        "quantity": quantity,
        "min_quantity": "1",
        "unit": "kg",
        "supplier": "Agro S.A.",
        "last_purchase": "2026-01-05",
        "unit_cost": "1000.00",
        "nota": "",
        "facility": str(facility.pk),
        "version": 1,
    }
    record.update(overrides)
    return record


def _line(supply_id, quantity, name="Concentrado"):
    return {"name": name, "quantity": quantity, "unit": "kg", "supply_id": str(supply_id)}


def _new_batch(facility, *lines, **overrides):
    record = {
        "id": str(uuid.uuid4()),
        "date": BATCH_DATE,
        "product_type": "leche",
        "quantity": "10",
        "unit": "L",
        "supplies_used": list(lines),
        "hours_worked": "1.00",
        "cost": "0",
        "sale_price": "0",
        "notes": "",
        "facility": str(facility.pk),
        "version": 1,
    }
    record.update(overrides)
    return record


def _new_vaccine(animal_id, supply_id=None, quantity="2", **overrides):
    record = {
        "id": str(uuid.uuid4()),
        "animal": str(animal_id),
        "vaccine_name": "Aftosa",
        "applied_at": APPLIED_AT,
        "expires_at": EXPIRES_AT,
        "dose": "1",
        "unit": "ml",
        "result": "exitoso",
        "treatment_cost": "0",
        "version": 1,
    }
    if supply_id is not None:
        record.update(supply_used=str(supply_id), quantity_used=quantity)
    record.update(overrides)
    return record


def _new_animal(facility, **overrides):
    record = {
        "id": str(uuid.uuid4()),
        "code": f"ANI-{uuid.uuid4().hex[:6]}",
        "name": "Mora",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-05-01",
        "weight_kg": "300.00",
        "health_status": "sano",
        "location": "Potrero 3",
        "purchase_price": "800000",
        "acquired_at": "2026-01-02",
        "facility": str(facility.pk),
        "version": 1,
    }
    record.update(overrides)
    return record


def _adjustment(supply, base, quantity, version=1):
    """El ajuste de stock offline del cliente actual: relativo, con su id."""
    return {
        "id": str(supply.pk),
        "name": supply.name,
        "quantity": quantity,
        "quantity_base": base,
        "adjustment_id": str(uuid.uuid4()),
        "version": version,
    }


def _movements(supply_id):
    return [
        (m.tipo, m.cantidad, m.reason)
        for m in StockMovement.objects.filter(supply_id=supply_id).order_by("created_at")
    ]


def _snapshot(tenant):
    """Lo que un reenvío no puede cambiar: qué filas hay, el stock y su kárdex.
    `version` y las notificaciones quedan fuera a propósito: el reenvío de un
    alta entra como update, sube `version` y deja su aviso de "actualizó"."""
    rows = {
        model.__name__: sorted(
            str(pk)
            for pk in (
                model.objects.filter(purchase__tenant=tenant)
                if model is PurchaseItem
                else model.objects.filter(tenant=tenant)
            ).values_list("pk", flat=True)
        )
        for model in _MODELS
    }
    stock = {str(s.pk): s.quantity for s in Supply.objects.filter(tenant=tenant)}
    kardex = sorted(
        (str(m.supply_id), m.tipo, m.cantidad, m.reason)
        for m in StockMovement.objects.filter(tenant=tenant)
    )
    return rows, stock, kardex


OPENING = StockMovement.StockReason.INVENTARIO_INICIAL
MANUAL = StockMovement.StockReason.AJUSTE_MANUAL
BATCH = StockMovement.StockReason.PRODUCCION_REGISTRADA
VACCINE = StockMovement.StockReason.VACUNA_REGISTRADA
IN, OUT = StockMovement.Tipo.ENTRADA, StockMovement.Tipo.SALIDA


# ── 1. El mismo push, dos veces ───────────────────────────────────────────────


def test_replaying_a_whole_push_writes_nothing_twice(tenant, admin, facility):
    """Un alta de cada modelo, con sus efectos entre módulos (el lote y la
    vacuna descuentan el insumo creado en el mismo push), enviada dos veces."""
    new_facility = {"id": str(uuid.uuid4()), "name": "Sede Norte", "version": 1}
    supply = _new_supply(facility, quantity="10")
    animal = _new_animal(facility)
    crop = {
        "id": str(uuid.uuid4()),
        "code": "CUL-001",
        "type": "bebidas",
        "variety": "CCN-51",
        "area_hectares": "2.50",
        "planting_date": "2025-03-01",
        "status": "activo",
        "planting_cost": "0",
        "maintenance_cost": "0",
        "facility": str(facility.pk),
        "version": 1,
    }
    tool = {
        "id": str(uuid.uuid4()),
        "code": "HER-001",
        "name": "Guadaña",
        "category": "maquinaria",
        "condition": "bueno",
        "purchase_cost": "0",
        "maintenance_cost": "0",
        "last_maintenance": "2026-01-05",
        "facility": str(facility.pk),
        "version": 1,
    }
    supplier = {
        "id": str(uuid.uuid4()),
        "name": "Agro S.A.",
        "nit": "900123456",
        "contact_name": "Ana",
        "phone": "3001234567",
        "email": "ventas@agro.test",
        "address": "Calle 1",
        "version": 1,
    }
    batch = _new_batch(facility, _line(supply["id"], 4))
    vaccine = _new_vaccine(animal["id"], supply["id"], "2")
    purchase = {
        "id": str(uuid.uuid4()),
        "supplier": supplier["id"],
        "date": "2026-01-08",
        "invoice_number": "F-1",
        "status": "pendiente",
        "facility": str(facility.pk),
        "version": 1,
        "items": [
            {
                "id": str(uuid.uuid4()),
                "supply": supply["id"],
                "quantity": "2",
                "unit_cost": "10.00",
            },
            {
                "id": str(uuid.uuid4()),
                "description": "Flete",
                "quantity": "1",
                "unit_cost": "5.50",
            },
        ],
    }
    loss = {
        "id": str(uuid.uuid4()),
        "cause": "clima",
        "description": "Granizada",
        "estimated_value": "150000.00",
        "occurred_at": "2026-01-09",
        "quantity": "1",
        "animal": animal["id"],
        "facility": str(facility.pk),
        "version": 1,
    }
    body = dict(
        facilities=[new_facility],
        animals=[animal],
        crops=[crop],
        supplies=[supply],
        tools=[tool],
        suppliers=[supplier],
        production_batches=[batch],
        vaccine_records=[vaccine],
        purchases=[purchase],
        losses=[loss],
    )

    first = _push(admin, **body)
    assert first["rejected"] == [], first
    assert len(first["accepted"]) == 10
    before = _snapshot(tenant)
    assert before[1] == {supply["id"]: Decimal("4")}

    # La respuesta se perdió: el outbox sigue igual y el cliente manda lo mismo.
    again = _push(admin, **body)

    assert again["rejected"] == [], again
    assert _snapshot(tenant) == before
    assert _movements(supply["id"]) == [
        (IN, Decimal("10"), OPENING),
        (OUT, Decimal("4"), BATCH),
        (OUT, Decimal("2"), VACCINE),
    ]


def test_a_resent_supply_creation_keeps_what_a_batch_consumed(tenant, admin, facility):
    supply = _new_supply(facility, quantity="10")
    batch = _new_batch(facility, _line(supply["id"], 4))
    _push(admin, supplies=[supply], production_batches=[batch])

    again = _push(admin, supplies=[supply], production_batches=[batch])

    # El alta reenviada entra como update y se acepta: el cliente la da por
    # sincronizada. Su cantidad es la del alta, no un ajuste.
    assert sorted(again["accepted"]) == sorted([supply["id"], batch["id"]])
    assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("6")
    assert not StockMovement.objects.filter(supply_id=supply["id"], reason=MANUAL).exists()
    assert ProductionBatch.objects.filter(tenant=tenant).count() == 1


def test_a_resent_supply_creation_keeps_what_a_vaccine_discounted(admin, facility, animal):
    supply = _new_supply(facility, quantity="10", category="vacuna", unit="dosis")
    vaccine = _new_vaccine(animal.pk, supply["id"], "3")
    _push(admin, supplies=[supply], vaccine_records=[vaccine])

    again = _push(admin, supplies=[supply], vaccine_records=[vaccine])

    assert sorted(again["accepted"]) == sorted([supply["id"], vaccine["id"]])
    assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("7")
    assert _movements(supply["id"]) == [(IN, Decimal("10"), OPENING), (OUT, Decimal("3"), VACCINE)]


def test_a_resent_supply_creation_keeps_the_rest_of_its_edit(admin, facility):
    """Lo que el usuario cambió antes del reintento sí viaja con el alta: solo
    la cantidad repetida deja de aplicarse."""
    supply = _new_supply(facility, quantity="10")
    batch = _new_batch(facility, _line(supply["id"], 4))
    _push(admin, supplies=[supply], production_batches=[batch])

    again = _push(admin, supplies=[{**supply, "name": "Concentrado lechero", "min_quantity": "3"}])

    assert again["accepted"] == [supply["id"]]
    saved = Supply.objects.get(pk=supply["id"])
    assert (saved.name, saved.min_quantity, saved.quantity) == (
        "Concentrado lechero",
        Decimal("3"),
        Decimal("6"),
    )


def test_an_absolute_quantity_other_than_the_opening_stock_still_applies(admin, facility):
    """El corte es exacto: solo la cantidad del alta se reconoce como reenvío.
    Otra cantidad absoluta sigue siendo lo que era, un ajuste contra el stock
    vigente (clientes anteriores)."""
    supply = _new_supply(facility, quantity="10")
    batch = _new_batch(facility, _line(supply["id"], 4))
    _push(admin, supplies=[supply], production_batches=[batch])

    data = _push(admin, supplies=[{"id": supply["id"], "quantity": "8", "version": 1}])

    assert data["accepted"] == [supply["id"]]
    assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("8")
    assert _movements(supply["id"])[-1] == (IN, Decimal("2"), MANUAL)


def test_the_opening_quantity_from_a_copy_that_saw_the_movements_still_applies(admin, facility):
    """Con el `updated_at` de su copia, un cliente anterior que ya vio el
    consumo y vuelve a dejar el stock en la cantidad inicial sí lo ajusta."""
    supply = _new_supply(facility, quantity="10")
    batch = _new_batch(facility, _line(supply["id"], 4))
    _push(admin, supplies=[supply], production_batches=[batch])
    seen = Supply.objects.get(pk=supply["id"]).updated_at.isoformat()

    data = _push(
        admin,
        supplies=[{"id": supply["id"], "quantity": "10", "updated_at": seen, "version": 1}],
    )

    assert data["accepted"] == [supply["id"]]
    assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("10")
    assert _movements(supply["id"])[-1] == (IN, Decimal("4"), MANUAL)


def test_a_resent_creation_with_a_relative_adjustment_adds_only_the_difference(admin, facility):
    """Lo que el servidor ya hace si el alta trae `quantity_base` y
    `adjustment_id` (hoy el cliente los quita de un alta): la primera vez nace
    con `quantity`; si el id ya existe, suma solo la diferencia, una vez."""
    supply = _new_supply(facility, quantity="10")
    batch = _new_batch(facility, _line(supply["id"], 4))
    _push(admin, supplies=[supply], production_batches=[batch])  # sin respuesta
    adjusted = {
        **supply,
        "quantity": "15",
        "quantity_base": "10",
        "adjustment_id": str(uuid.uuid4()),
    }

    first_retry = _push(admin, supplies=[adjusted], production_batches=[batch])
    second_retry = _push(admin, supplies=[adjusted], production_batches=[batch])

    assert first_retry["rejected"] == second_retry["rejected"] == []
    assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("11")
    assert _movements(supply["id"]) == [
        (IN, Decimal("10"), OPENING),
        (OUT, Decimal("4"), BATCH),
        (IN, Decimal("5"), MANUAL),
    ]


def test_a_first_time_creation_ignores_the_adjustment_fields(admin, facility):
    supply = _new_supply(
        facility, quantity="15", quantity_base="10", adjustment_id=str(uuid.uuid4())
    )

    data = _push(admin, supplies=[supply])

    assert data["accepted"] == [supply["id"]]
    assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("15")
    assert _movements(supply["id"]) == [(IN, Decimal("15"), OPENING)]


def test_replaying_an_adjustment_a_batch_and_a_vaccine_moves_stock_once(
    tenant, admin, facility, animal, sal
):
    """Insumo que ya existía: su ajuste relativo (con `adjustment_id`), el
    consumo de un lote y el descuento de una vacuna, reenviados juntos."""
    body = dict(
        supplies=[_adjustment(sal, "10", "15")],
        production_batches=[_new_batch(facility, _line(sal.pk, 4, "Sal"))],
        vaccine_records=[_new_vaccine(animal.pk, sal.pk, "2")],
    )
    first = _push(admin, **body)
    assert len(first["accepted"]) == 3

    again = _push(admin, **body)

    assert again["rejected"] == []
    # El insumo vuelve como conflicto (su `version` ya subió) con el stock real.
    assert [(c["id"], c["quantity"]) for c in again["conflicts"]] == [(str(sal.pk), "9.000")]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("9")
    assert _movements(sal.pk) == [
        (IN, Decimal("5"), MANUAL),
        (OUT, Decimal("4"), BATCH),
        (OUT, Decimal("2"), VACCINE),
    ]
    assert ProductionBatch.objects.filter(tenant=tenant).count() == 1
    assert VaccineRecord.objects.filter(tenant=tenant).count() == 1


# ── 2. Orden entre modelos que el orden fijo ya resuelve ──────────────────────


def test_a_stock_entry_and_the_batch_that_needs_it_in_one_push(admin, facility, sal):
    """Sin conexión: entran 5 (10 -> 15) y después un lote gasta 12. El push
    aplica `supplies` antes que `production_batches`, que es el orden en que
    pasó: el lote encuentra el stock que necesita."""
    batch = _new_batch(facility, _line(sal.pk, 12, "Sal"))

    data = _push(admin, supplies=[_adjustment(sal, "10", "15")], production_batches=[batch])

    assert sorted(data["accepted"]) == sorted([str(sal.pk), batch["id"]])
    sal.refresh_from_db()
    assert sal.quantity == Decimal("3")


def test_a_batch_and_a_later_adjustment_of_its_supply_commute(admin, facility, sal):
    """Sin conexión: un lote gasta 8 (el dispositivo muestra 2) y después salen
    2 más (muestra 0). El ajuste viaja como diferencia (-2 sobre la base 10) y
    el servidor lo aplica antes que el lote: el resultado es el mismo."""
    batch = _new_batch(facility, _line(sal.pk, 8, "Sal"))

    data = _push(admin, supplies=[_adjustment(sal, "10", "8")], production_batches=[batch])

    assert sorted(data["accepted"]) == sorted([str(sal.pk), batch["id"]])
    sal.refresh_from_db()
    assert sal.quantity == Decimal("0")


# ── 3. Huecos conocidos (no se arreglan solo en el backend) ───────────────────

_NEEDS_PROTOCOL = "Estructural: el push trae el estado final por registro, no las operaciones. "
_NEEDS_CLIENT = "Se arregla en el cliente, no en el backend. "
_NEEDS_CLIENT_ID = (
    "Estructural: la escritura REST no lleva un id del cliente, así que el servidor "
    "no puede saber que la entrada del outbox es la misma operación. "
)
_NEEDS_ORDER = (
    "Estructural: el push no dice en qué orden pasaron las cosas y el servidor "
    "aplica modelo por modelo. "
)


def _delete(record_id, version=1):
    return {"id": str(record_id), "deleted_at": "2026-02-01T12:00:00Z", "version": version}


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_PROTOCOL
    + "El outbox fusiona los ajustes de un insumo en una entrada que conserva la base "
    "del primero y el `adjustment_id` del último: si el primero ya se aplicó en un "
    "push sin respuesta, el reintento lo vuelve a sumar (queda en 22).",
)
def test_an_adjustment_made_after_a_lost_response_adds_only_itself(admin, sal):
    # +5 sin conexión (10 -> 15). El push llega, la respuesta no.
    _push(admin, supplies=[_adjustment(sal, "10", "15")])
    # Antes del reintento, +2 más: la entrada queda en 17 sobre la misma base,
    # con un `adjustment_id` nuevo.
    _push(admin, supplies=[_adjustment(sal, "10", "17")])

    sal.refresh_from_db()
    assert sal.quantity == Decimal("17")


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_CLIENT
    + "Un ajuste hecho después de un alta sin respuesta se fusiona en el alta como "
    "cantidad absoluta (`withStockBase` quita `quantity_base` de un alta): el servidor "
    "no distingue esa cantidad de un stock nuevo y deshace el consumo (queda en 15). "
    "Con la base y el `adjustment_id` en el alta, el servidor ya suma solo la "
    "diferencia (`test_a_resent_creation_with_a_relative_adjustment_...`).",
)
def test_a_creation_resent_with_a_later_adjustment_keeps_what_a_batch_consumed(admin, facility):
    supply = _new_supply(facility, quantity="10")
    batch = _new_batch(facility, _line(supply["id"], 4))
    _push(admin, supplies=[supply], production_batches=[batch])  # sin respuesta

    # +5 sin conexión antes del reintento: el dispositivo muestra 10 + 5 - 4.
    _push(admin, supplies=[{**supply, "quantity": "15"}], production_batches=[batch])

    assert Supply.objects.get(pk=supply["id"]).quantity == Decimal("11")


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_CLIENT_ID
    + "`offlineMutation` encola el alta cuando el `fetch` falla, también si el "
    "servidor ya la guardó: el push la crea otra vez con otro id y descuenta dos veces.",
)
def test_a_rest_create_whose_answer_was_lost_is_not_created_again(tenant, admin, facility, sal):
    record = _new_batch(facility, _line(sal.pk, 4, "Sal"))
    body = {key: value for key, value in record.items() if key not in ("id", "version")}
    resp = _client(admin).post("/api/v1/production/batches/", body, format="json")
    assert resp.status_code == 201, resp.content

    # La respuesta del POST se perdió: el cliente lo encola con su propio id.
    _push(admin, production_batches=[record])

    assert ProductionBatch.objects.filter(tenant=tenant).count() == 1
    sal.refresh_from_db()
    assert sal.quantity == Decimal("6")


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_CLIENT_ID + "`adjustStock` encola el ajuste cuando el `fetch` falla, también si "
    "`adjust-stock` ya lo aplicó: el push lo suma otra vez (queda en 20).",
)
def test_a_rest_adjustment_whose_answer_was_lost_is_not_applied_again(admin, sal):
    resp = _client(admin).post(
        f"/api/v1/inventory/supplies/{sal.pk}/adjust-stock/",
        {"tipo": "entrada", "cantidad": "5", "nota": ""},
        format="json",
    )
    assert resp.status_code in (200, 201), resp.content

    # La respuesta se perdió: el cliente encola el mismo +5 sobre su copia de 10.
    _push(admin, supplies=[_adjustment(sal, "10", "15")])

    sal.refresh_from_db()
    assert sal.quantity == Decimal("15")


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_PROTOCOL
    + "El alta reenviada entra como update y sube `version` a 2; el cliente no suma "
    "versión tras un alta aceptada y sigue en 1. Si edita sin conexión antes del "
    "pull siguiente, esa edición vuelve como conflicto y se pierde. Hace falta que "
    "la respuesta diga la `version` final o que el registro diga que es un alta.",
)
def test_an_edit_after_a_resent_creation_is_not_a_conflict(admin, facility):
    animal = _new_animal(facility)
    _push(admin, animals=[animal])
    _push(admin, animals=[animal])  # la respuesta del primero se perdió

    data = _push(admin, animals=[{"id": animal["id"], "name": "Morita", "version": 1}])

    assert data["accepted"] == [animal["id"]]
    assert Animal.objects.get(pk=animal["id"]).name == "Morita"


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_ORDER
    + "`supplies` va antes que `production_batches`: el insumo se borra primero y "
    "el lote, que se creó cuando el insumo existía, se rechaza.",
)
def test_a_batch_and_the_later_delete_of_its_supply_both_apply(tenant, admin, facility, sal):
    batch = _new_batch(facility, _line(sal.pk, 4, "Sal"))

    data = _push(admin, production_batches=[batch], supplies=[_delete(sal.pk)])

    assert data["rejected"] == []
    assert ProductionBatch.objects.filter(pk=batch["id"]).exists()
    assert Supply.objects.get(pk=sal.pk).deleted_at is not None


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_ORDER
    + "`supplies` va antes que `vaccine_records`: el insumo se borra primero y la "
    "vacuna, que lo descontó cuando existía, se rechaza.",
)
def test_a_vaccine_and_the_later_delete_of_its_supply_both_apply(admin, animal, sal):
    vaccine = _new_vaccine(animal.pk, sal.pk, "2")

    data = _push(admin, vaccine_records=[vaccine], supplies=[_delete(sal.pk)])

    assert data["rejected"] == []
    assert VaccineRecord.objects.filter(pk=vaccine["id"]).exists()


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_ORDER
    + "`facilities` va primero: la sede se borra antes de crear el registro que "
    'nació en ella, y ese registro se rechaza ("Esa sede fue eliminada").',
)
def test_a_record_and_the_later_delete_of_its_facility_both_apply(tenant, admin, facility):
    other = Facility.objects.create(tenant=tenant, name="Sede Sur")
    animal = _new_animal(other)

    data = _push(admin, animals=[animal], facilities=[_delete(other.pk)])

    assert data["rejected"] == []
    assert Animal.objects.filter(pk=animal["id"]).exists()


@pytest.mark.xfail(
    strict=True,
    reason=_NEEDS_ORDER + "`production_batches` va antes que `vaccine_records`: el lote se valida "
    "contra el stock de antes de que el borrado de la vacuna lo devuelva, y se "
    "rechaza por stock insuficiente.",
)
def test_a_vaccine_delete_returns_stock_before_the_batch_that_needs_it(
    admin, facility, animal, sal
):
    vaccine = _new_vaccine(animal.pk, sal.pk, "10")
    assert _push(admin, vaccine_records=[vaccine])["accepted"] == [vaccine["id"]]  # stock: 0
    batch = _new_batch(facility, _line(sal.pk, 6, "Sal"))

    # Sin conexión: se borra la vacuna (el dispositivo muestra 10) y luego el lote gasta 6.
    data = _push(admin, vaccine_records=[_delete(vaccine["id"])], production_batches=[batch])

    assert data["rejected"] == []
    sal.refresh_from_db()
    assert sal.quantity == Decimal("4")
