"""`POST /api/v1/sync/` aplica las mismas reglas que la API REST.

El outbox del cliente entra por aquí: si el push no valida rol, plan, sede, FK
del tenant y los validadores de campo, cualquier regla REST se salta mandando el
mismo cambio sin conexión. Cada regla tiene su test; un registro rechazado vuelve
en `rejected` con el motivo, nunca como 500.
"""

import uuid
from datetime import date, timedelta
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
from inventory.models import StockMovement, Supply, Tool
from production.models import ProductionBatch

SYNC_URL = "/api/v1/sync/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return c


def _user(tenant, role=User.Role.ADMIN, tag=""):
    return User.objects.create_user(
        email=f"{role}{tag}-{uuid.uuid4().hex[:6]}@push.com",
        password="pass1234",
        tenant=tenant,
        role=role,
        position="Veterinario",
    )


def _push(user, **models):
    resp = _client(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _animal_payload(**overrides):
    payload = {
        "id": str(uuid.uuid4()),
        "code": f"C-{uuid.uuid4().hex[:6]}",
        "name": "Lola",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-05-01",
        "weight_kg": "300.00",
        "health_status": "sano",
        "location": "Potrero 3",
        "purchase_price": "800000",
        "version": 1,
    }
    payload.update(overrides)
    return payload


def _make_animal(tenant, **kwargs):
    defaults = dict(
        code=f"A-{uuid.uuid4().hex[:6]}",
        name="Vaca",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        location="Potrero 1",
        purchase_price=Decimal("1500000"),
    )
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, **defaults)


def _rejected(data, record_id):
    return next(r for r in data["rejected"] if r["id"] == str(record_id))


@pytest.fixture
def tenant(db):
    return Tenant.objects.create(name="PushFarm", plan=Tenant.Plan.PROFESIONAL)


# ── Forma de la respuesta ──────────────────────────────────────────────────


@pytest.mark.django_db
def test_respuesta_trae_listas_planas(tenant):
    admin = _user(tenant)
    payload = _animal_payload()

    data = _push(admin, animals=[payload])

    assert data["accepted"] == [payload["id"]]
    assert data["conflicts"] == []
    assert data["rejected"] == []


# ── Rol ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_solo_lectura_no_crea(tenant):
    reader = _user(tenant, User.Role.READONLY)
    payload = _animal_payload()

    data = _push(reader, animals=[payload])

    assert data["accepted"] == []
    rejected = _rejected(data, payload["id"])
    assert rejected["model"] == "animals"
    assert rejected["record"] is None
    assert not Animal.objects.filter(pk=payload["id"]).exists()


@pytest.mark.django_db
def test_solo_lectura_no_edita_y_recibe_la_copia_del_servidor(tenant):
    reader = _user(tenant, User.Role.READONLY)
    animal = _make_animal(tenant, name="Original")

    data = _push(reader, animals=[{"id": str(animal.pk), "name": "Cambiado", "version": 1}])

    rejected = _rejected(data, animal.pk)
    assert rejected["record"]["name"] == "Original"
    animal.refresh_from_db()
    assert animal.name == "Original"


@pytest.mark.django_db
def test_operador_crea_y_edita_pero_no_borra(tenant):
    operator = _user(tenant, User.Role.OPERATOR)
    animal = _make_animal(tenant)
    payload = _animal_payload()

    data = _push(
        operator,
        animals=[
            payload,
            {"id": str(animal.pk), "name": "Editada", "version": 1},
        ],
    )
    assert set(data["accepted"]) == {payload["id"], str(animal.pk)}

    data = _push(
        operator,
        animals=[{"id": str(animal.pk), "deleted_at": timezone.now().isoformat(), "version": 2}],
    )
    assert data["accepted"] == []
    assert _rejected(data, animal.pk)["detail"] == (
        "Solo un administrador puede eliminar registros."
    )
    animal.refresh_from_db()
    assert animal.deleted_at is None


# ── Plan ───────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_herramientas_no_se_crean_en_semilla(db):
    semilla = Tenant.objects.create(name="Semilla", plan=Tenant.Plan.SEMILLA)
    admin = _user(semilla)
    tool_id = str(uuid.uuid4())

    data = _push(admin, tools=[{"id": tool_id, "name": "Pala", "condition": "bueno"}])

    assert _rejected(data, tool_id)["detail"] == "Este módulo no está disponible en tu plan."
    assert not Tool.objects.filter(pk=tool_id).exists()


@pytest.mark.django_db
def test_herramientas_en_profesional_guardan_los_costos(tenant):
    admin = _user(tenant)
    tool_id = str(uuid.uuid4())

    data = _push(
        admin,
        tools=[
            {
                "id": tool_id,
                "name": "Guadaña",
                "condition": "bueno",
                "purchase_cost": "120000",
                "maintenance_cost": "15000",
            }
        ],
    )

    assert data["accepted"] == [tool_id]
    tool = Tool.objects.get(pk=tool_id)
    assert tool.purchase_cost == Decimal("120000")
    assert tool.maintenance_cost == Decimal("15000")


# ── FK del tenant y validadores de campo ───────────────────────────────────


@pytest.mark.django_db
def test_sede_de_otro_tenant_se_rechaza(tenant):
    admin = _user(tenant)
    other = Tenant.objects.create(name="Otra")
    foreign = Facility.objects.create(tenant=other, name="Ajena")
    payload = _animal_payload(facility=str(foreign.pk))

    data = _push(admin, animals=[payload])

    assert "facility" in _rejected(data, payload["id"])["errors"]
    assert not Animal.objects.filter(pk=payload["id"]).exists()


@pytest.mark.django_db
def test_vacuna_con_animal_de_otro_tenant_se_rechaza(tenant):
    admin = _user(tenant)
    other = Tenant.objects.create(name="Otra")
    foreign_animal = _make_animal(other)
    record_id = str(uuid.uuid4())

    data = _push(
        admin,
        vaccine_records=[
            {
                "id": record_id,
                "animal": str(foreign_animal.pk),
                "vaccine_name": "Aftosa",
                "applied_at": "2026-01-10T10:00:00Z",
                "expires_at": "2027-01-10",
            }
        ],
    )

    assert "animal" in _rejected(data, record_id)["errors"]
    assert not VaccineRecord.objects.filter(pk=record_id).exists()


@pytest.mark.django_db
def test_validadores_rest_aplican(tenant):
    admin = _user(tenant)
    future = (date.today() + timedelta(days=3)).isoformat()
    animal = _animal_payload(birth_date=future)
    supply_id = str(uuid.uuid4())

    data = _push(
        admin,
        animals=[animal],
        supplies=[
            {
                "id": supply_id,
                "name": "Sal",
                "category": "alimento",
                "unit": "kg",
                "quantity": "-1",
            }
        ],
    )

    assert "birth_date" in _rejected(data, animal["id"])["errors"]
    assert "quantity" in _rejected(data, supply_id)["errors"]
    assert data["accepted"] == []


@pytest.mark.django_db
def test_vacuna_guarda_treatment_cost(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)
    record_id = str(uuid.uuid4())

    data = _push(
        admin,
        vaccine_records=[
            {
                "id": record_id,
                "animal": str(animal.pk),
                "vaccine_name": "Aftosa",
                "applied_at": "2026-01-10T10:00:00Z",
                "expires_at": "2027-01-10",
                "treatment_cost": "25000",
                "event_type": "vacunacion",
                "responsible": str(admin.pk),
                "hours_worked": "1",
            }
        ],
    )

    assert data["accepted"] == [record_id]
    assert VaccineRecord.objects.get(pk=record_id).treatment_cost == Decimal("25000")


@pytest.mark.django_db
def test_codigo_duplicado_se_rechaza_sin_tumbar_el_lote(tenant):
    admin = _user(tenant)
    _make_animal(tenant, code="DUP")
    dup = _animal_payload(code="DUP")
    ok = _animal_payload()

    data = _push(admin, animals=[dup, ok])

    assert data["accepted"] == [ok["id"]]
    assert "code" in _rejected(data, dup["id"])["errors"]


@pytest.mark.django_db
def test_id_de_otro_tenant_no_se_pisa(tenant):
    admin = _user(tenant)
    other = Tenant.objects.create(name="Otra")
    foreign = _make_animal(other, name="Ajena")

    data = _push(admin, animals=[_animal_payload(id=str(foreign.pk), name="Mía")])

    rejected = _rejected(data, foreign.pk)
    assert rejected["record"] is None
    foreign.refresh_from_db()
    assert foreign.name == "Ajena"
    assert foreign.tenant == other


@pytest.mark.django_db
def test_id_invalido_se_rechaza(tenant):
    admin = _user(tenant)
    data = _push(admin, animals=[_animal_payload(id="no-es-uuid")])
    assert _rejected(data, "no-es-uuid")["detail"] == "El id del registro no es válido."


# ── Sede permitida ─────────────────────────────────────────────────────────


@pytest.fixture
def two_sites(tenant):
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    scoped = _user(tenant, User.Role.OPERATOR, tag="scoped")
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    return a, b, scoped


@pytest.mark.django_db
def test_acotado_no_crea_en_otra_sede(two_sites):
    a, b, scoped = two_sites
    inside = _animal_payload(facility=str(a.pk))
    outside = _animal_payload(facility=str(b.pk))
    unassigned = _animal_payload()

    data = _push(scoped, animals=[inside, outside, unassigned])

    assert set(data["accepted"]) == {inside["id"], unassigned["id"]}
    assert "facility" in _rejected(data, outside["id"])["errors"]
    assert not Animal.objects.filter(pk=outside["id"]).exists()


@pytest.mark.django_db
def test_acotado_no_edita_ni_borra_registros_de_otra_sede(tenant, two_sites):
    _, b, scoped = two_sites
    animal = _make_animal(tenant, facility=b, name="De B")

    data = _push(
        scoped,
        animals=[{"id": str(animal.pk), "name": "Tocada", "version": 1}],
    )
    rejected = _rejected(data, animal.pk)
    assert rejected["record"] is None  # no filtra datos de una sede ajena

    _push(
        scoped,
        animals=[{"id": str(animal.pk), "deleted_at": timezone.now().isoformat(), "version": 1}],
    )
    animal.refresh_from_db()
    assert animal.name == "De B"
    assert animal.deleted_at is None


@pytest.mark.django_db
def test_acotado_no_mueve_un_registro_a_otra_sede(tenant, two_sites):
    a, b, scoped = two_sites
    animal = _make_animal(tenant, facility=a)

    data = _push(
        scoped,
        animals=[{"id": str(animal.pk), "facility": str(b.pk), "version": 1}],
    )

    assert "facility" in _rejected(data, animal.pk)["errors"]
    animal.refresh_from_db()
    assert animal.facility == a


@pytest.mark.django_db
def test_acotado_no_vacuna_animales_de_otra_sede(tenant, two_sites):
    _, b, scoped = two_sites
    animal = _make_animal(tenant, facility=b)
    record_id = str(uuid.uuid4())

    data = _push(
        scoped,
        vaccine_records=[
            {
                "id": record_id,
                "animal": str(animal.pk),
                "vaccine_name": "Aftosa",
                "applied_at": "2026-01-10T10:00:00Z",
                "expires_at": "2027-01-10",
            }
        ],
    )

    assert "animal" in _rejected(data, record_id)["errors"]


# ── Responsable ────────────────────────────────────────────────────────────


def _batch_payload(**overrides):
    payload = {
        "id": str(uuid.uuid4()),
        "date": "2026-01-10",
        "product_type": "leche",
        "quantity": "10",
        "unit": "L",
        "supplies_used": [],
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_operador_queda_como_responsable_de_lo_que_crea(tenant):
    admin = _user(tenant)
    operator = _user(tenant, User.Role.OPERATOR)
    payload = _batch_payload(responsible=str(admin.pk))

    data = _push(operator, production_batches=[payload])

    assert data["accepted"] == [payload["id"]]
    assert ProductionBatch.objects.get(pk=payload["id"]).responsible == operator


@pytest.mark.django_db
def test_operador_no_cambia_el_responsable(tenant):
    admin = _user(tenant)
    operator = _user(tenant, User.Role.OPERATOR)
    batch = ProductionBatch.objects.create(
        tenant=tenant,
        date=date(2026, 1, 10),
        product_type="leche",
        quantity=Decimal("10"),
        unit="L",
        responsible=admin,
    )

    same = _push(
        operator,
        production_batches=[
            {"id": str(batch.pk), "responsible": str(admin.pk), "notes": "ok", "version": 1}
        ],
    )
    assert same["accepted"] == [str(batch.pk)]

    changed = _push(
        operator,
        production_batches=[{"id": str(batch.pk), "responsible": str(operator.pk), "version": 2}],
    )
    assert _rejected(changed, batch.pk)["detail"] == "Solo Admin puede cambiar el responsable."
    batch.refresh_from_db()
    assert batch.responsible == admin


# ── Borrado, versión y stock ───────────────────────────────────────────────


@pytest.mark.django_db
def test_creado_y_borrado_sin_conexion_se_acepta_sin_crear(tenant):
    admin = _user(tenant)
    record_id = str(uuid.uuid4())

    data = _push(
        admin,
        animals=[{"id": record_id, "deleted_at": timezone.now().isoformat()}],
    )

    assert data["accepted"] == [record_id]
    assert not Animal.objects.filter(pk=record_id).exists()


@pytest.mark.django_db
def test_dos_ediciones_offline_con_version_se_aceptan(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)

    first = _push(admin, animals=[{"id": str(animal.pk), "name": "Una", "version": 1}])
    assert first["accepted"] == [str(animal.pk)]
    animal.refresh_from_db()
    assert animal.version == 2

    second = _push(admin, animals=[{"id": str(animal.pk), "name": "Dos", "version": 2}])
    assert second["accepted"] == [str(animal.pk)]
    animal.refresh_from_db()
    assert animal.name == "Dos"
    assert animal.version == 3


@pytest.mark.django_db
def test_editar_un_registro_borrado_es_conflicto(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)
    animal.soft_delete()

    data = _push(admin, animals=[{"id": str(animal.pk), "name": "Revive", "version": 5}])

    assert data["accepted"] == []
    assert data["conflicts"][0]["id"] == str(animal.pk)
    assert data["conflicts"][0]["deleted_at"] is not None


@pytest.mark.django_db
def test_borrar_un_registro_ya_borrado_se_acepta(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)
    animal.soft_delete()

    data = _push(
        admin,
        animals=[{"id": str(animal.pk), "deleted_at": timezone.now().isoformat(), "version": 1}],
    )

    assert data["accepted"] == [str(animal.pk)]


@pytest.mark.django_db
def test_insumo_creado_por_sync_deja_entrada_inicial(tenant):
    admin = _user(tenant)
    with_stock = str(uuid.uuid4())
    empty = str(uuid.uuid4())

    data = _push(
        admin,
        supplies=[
            {
                "id": with_stock,
                "name": "Sal",
                "category": "alimento",
                "unit": "kg",
                "quantity": "7",
            },
            {"id": empty, "name": "Cal", "category": "otro", "unit": "kg", "quantity": "0"},
        ],
    )

    assert set(data["accepted"]) == {with_stock, empty}
    movement = StockMovement.objects.get(supply_id=with_stock)
    assert movement.tipo == StockMovement.Tipo.ENTRADA
    assert movement.cantidad == Decimal("7")
    assert movement.cantidad_anterior == 0
    assert movement.cantidad_nueva == Decimal("7")
    assert movement.reason == StockMovement.StockReason.INVENTARIO_INICIAL
    assert movement.user == admin
    assert not StockMovement.objects.filter(supply_id=empty).exists()
    assert Supply.objects.get(pk=with_stock).quantity == Decimal("7")


@pytest.mark.django_db
def test_cuerpo_que_no_es_objeto_es_400(tenant):
    admin = _user(tenant)
    resp = _client(admin).post(SYNC_URL, [1, 2], format="json")
    assert resp.status_code == 400
    assert "detail" in resp.json()


# ── Vacunas: descuento de stock y alertas ──────────────────────────────────


def _vaccine_payload(animal, responsible, **overrides):
    payload = {
        "id": str(uuid.uuid4()),
        "animal": str(animal.pk),
        "event_type": "vacunacion",
        "responsible": str(responsible.pk),
        "hours_worked": "1",
        "vaccine_name": "Aftosa",
        "applied_at": "2026-01-10T10:00:00Z",
        "expires_at": "2027-01-10",
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_vacuna_creada_por_sync_descuenta_el_insumo(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)
    supply = Supply.objects.create(
        tenant=tenant, name="Aftosa", category="vacuna", unit="dosis", quantity=Decimal("10")
    )
    payload = _vaccine_payload(animal, admin, supply_used=str(supply.pk), quantity_used="3")

    data = _push(admin, vaccine_records=[payload])

    assert data["accepted"] == [payload["id"]]
    supply.refresh_from_db()
    assert supply.quantity == Decimal("7")
    record = VaccineRecord.objects.get(pk=payload["id"])
    assert record.quantity_used == Decimal("3")
    movement = StockMovement.objects.get(supply=supply)
    assert movement.tipo == StockMovement.Tipo.SALIDA
    assert movement.reason == StockMovement.StockReason.VACUNA_REGISTRADA
    assert movement.cantidad == Decimal("3")


@pytest.mark.django_db
def test_vacuna_sin_stock_suficiente_se_rechaza_sin_crear_nada(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)
    supply = Supply.objects.create(
        tenant=tenant, name="Aftosa", category="vacuna", unit="dosis", quantity=Decimal("1")
    )
    payload = _vaccine_payload(animal, admin, supply_used=str(supply.pk), quantity_used="3")

    data = _push(admin, vaccine_records=[payload])

    assert "quantity_used" in _rejected(data, payload["id"])["errors"]
    assert not VaccineRecord.objects.filter(pk=payload["id"]).exists()
    supply.refresh_from_db()
    assert supply.quantity == Decimal("1")
    assert not StockMovement.objects.filter(supply=supply).exists()


@pytest.mark.django_db
def test_editar_una_vacuna_por_sync_no_mueve_stock(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)
    supply = Supply.objects.create(
        tenant=tenant, name="Aftosa", category="vacuna", unit="dosis", quantity=Decimal("10")
    )
    payload = _vaccine_payload(animal, admin, supply_used=str(supply.pk), quantity_used="3")
    _push(admin, vaccine_records=[payload])

    data = _push(
        admin,
        vaccine_records=[
            {"id": payload["id"], "quantity_used": "5", "vaccine_name": "Otra", "version": 1}
        ],
    )

    assert data["accepted"] == [payload["id"]]
    record = VaccineRecord.objects.get(pk=payload["id"])
    assert record.vaccine_name == "Otra"
    assert record.quantity_used == Decimal("3")
    supply.refresh_from_db()
    assert supply.quantity == Decimal("7")
    assert StockMovement.objects.filter(supply=supply).count() == 1


@pytest.mark.django_db
def test_pull_de_vacunas_trae_las_alertas(tenant):
    admin = _user(tenant)
    animal = _make_animal(tenant)
    today = timezone.localdate()
    expired = VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name="Vieja",
        applied_at=timezone.now() - timedelta(days=400),
        expires_at=today - timedelta(days=1),
    )
    due = VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name="Pronto",
        applied_at=timezone.now() - timedelta(days=300),
        expires_at=today + timedelta(days=10),
    )

    rows = {
        r["id"]: r
        for r in _client(admin)
        .get(SYNC_URL, {"models": "vaccine_records"})
        .json()["vaccine_records"]
    }

    assert rows[str(expired.pk)]["is_expired"] is True
    assert rows[str(expired.pk)]["is_due_soon"] is False
    assert rows[str(due.pk)]["is_expired"] is False
    assert rows[str(due.pk)]["is_due_soon"] is True


# ── Stock: lotes de producción y ajustes offline de insumos ────────────────


def _supply(tenant, quantity="10", **kwargs):
    defaults = dict(name=f"Sal {uuid.uuid4().hex[:4]}", category="alimento", unit="kg")
    defaults.update(kwargs)
    return Supply.objects.create(tenant=tenant, quantity=Decimal(quantity), **defaults)


def _line(supply, quantity):
    return {"name": supply.name, "quantity": quantity, "unit": "kg", "supply_id": str(supply.pk)}


@pytest.mark.django_db
def test_lote_creado_por_sync_descuenta_sus_insumos(tenant):
    admin = _user(tenant)
    sal = _supply(tenant, "10")
    payload = _batch_payload(
        supplies_used=[_line(sal, 4), {"name": "Agua", "quantity": 2, "unit": "L"}]
    )

    data = _push(admin, production_batches=[payload])

    assert data["accepted"] == [payload["id"]]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("6")
    batch = ProductionBatch.objects.get(pk=payload["id"])
    movement = StockMovement.objects.get(supply=sal)
    assert movement.tipo == StockMovement.Tipo.SALIDA
    assert movement.reason == StockMovement.StockReason.PRODUCCION_REGISTRADA
    assert movement.cantidad == Decimal("4")
    assert movement.nota == f"Lote {batch.batch_code}"
    assert StockMovement.objects.count() == 1


@pytest.mark.django_db
def test_lote_sin_stock_suficiente_se_rechaza_sin_escribir_nada(tenant):
    admin = _user(tenant)
    enough = _supply(tenant, "10")
    short = _supply(tenant, "1")
    payload = _batch_payload(supplies_used=[_line(enough, 4), _line(short, 3)])

    data = _push(admin, production_batches=[payload])

    rejected = _rejected(data, payload["id"])
    assert "Stock insuficiente" in rejected["detail"]
    assert "insufficient_supplies" in rejected["errors"]
    assert not ProductionBatch.objects.filter(pk=payload["id"]).exists()
    enough.refresh_from_db()
    short.refresh_from_db()
    assert enough.quantity == Decimal("10")
    assert short.quantity == Decimal("1")
    assert not StockMovement.objects.exists()


@pytest.mark.django_db
def test_lote_con_insumo_repetido_se_valida_por_la_suma(tenant):
    """Un mismo insumo en dos líneas cuya suma excede el stock se rechaza con
    `insufficient_supplies` y `requested` agrupado, aunque cada línea sola
    quepa en el stock disponible."""
    admin = _user(tenant)
    sal = _supply(tenant, "10")
    payload = _batch_payload(supplies_used=[_line(sal, 6), _line(sal, 6)])

    data = _push(admin, production_batches=[payload])

    rejected = _rejected(data, payload["id"])
    assert "Stock insuficiente" in rejected["detail"]
    entries = rejected["errors"]["insufficient_supplies"]
    assert len(entries) == 1
    assert entries[0]["supply_id"] == str(sal.pk)
    # Caso 3 del contrato de errores: available/requested son números, igual
    # que en la respuesta REST del mismo error, no texto.
    assert entries[0]["requested"] == 12.0
    assert isinstance(entries[0]["requested"], float)
    assert entries[0]["available"] == 10.0
    assert isinstance(entries[0]["available"], float)
    assert not ProductionBatch.objects.filter(pk=payload["id"]).exists()
    sal.refresh_from_db()
    assert sal.quantity == Decimal("10")
    assert not StockMovement.objects.exists()


@pytest.mark.django_db
def test_lote_con_insumo_repetido_cuya_suma_cabe_descuenta_el_total(tenant):
    admin = _user(tenant)
    sal = _supply(tenant, "10")
    payload = _batch_payload(supplies_used=[_line(sal, 4), _line(sal, 3)])

    data = _push(admin, production_batches=[payload])

    assert data["accepted"] == [payload["id"]]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("3")
    assert StockMovement.objects.filter(supply=sal).count() == 2


@pytest.mark.django_db
def test_lote_con_insumo_borrado_se_rechaza(tenant):
    admin = _user(tenant)
    gone = _supply(tenant, "10")
    gone.soft_delete()
    payload = _batch_payload(supplies_used=[_line(gone, 1)])

    data = _push(admin, production_batches=[payload])

    assert "supplies_used" in _rejected(data, payload["id"])["errors"]
    assert not ProductionBatch.objects.filter(pk=payload["id"]).exists()


@pytest.mark.django_db
def test_acotado_no_descuenta_insumos_de_otra_sede(tenant, two_sites):
    _, b, scoped = two_sites
    foreign = _supply(tenant, "10", facility=b)
    payload = _batch_payload(supplies_used=[_line(foreign, 1)])

    data = _push(scoped, production_batches=[payload])

    assert "supplies_used" in _rejected(data, payload["id"])["errors"]
    foreign.refresh_from_db()
    assert foreign.quantity == Decimal("10")


@pytest.mark.django_db
def test_editar_un_lote_por_sync_descuenta_la_diferencia(tenant):
    """El resto de la regla (devolver, borrar, reintentos, conflictos) está en
    `tests/test_batch_stock_lifecycle.py`."""
    admin = _user(tenant)
    sal = _supply(tenant, "10")
    payload = _batch_payload(supplies_used=[_line(sal, 4)])
    _push(admin, production_batches=[payload])

    data = _push(
        admin,
        production_batches=[
            {"id": payload["id"], "supplies_used": [_line(sal, 9)], "notes": "x", "version": 1}
        ],
    )

    assert data["accepted"] == [payload["id"]]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("1")
    assert StockMovement.objects.filter(supply=sal).count() == 2


@pytest.mark.django_db
def test_ajuste_offline_de_insumo_deja_movimiento(tenant):
    admin = _user(tenant)
    sal = _supply(tenant, "10")

    down = _push(admin, supplies=[{"id": str(sal.pk), "quantity": "7.5", "version": 1}])
    assert down["accepted"] == [str(sal.pk)]
    same = _push(admin, supplies=[{"id": str(sal.pk), "quantity": "7.50", "version": 2}])
    assert same["accepted"] == [str(sal.pk)]
    up = _push(admin, supplies=[{"id": str(sal.pk), "quantity": "9", "version": 3}])
    assert up["accepted"] == [str(sal.pk)]

    sal.refresh_from_db()
    assert sal.quantity == Decimal("9")
    salida, entrada = StockMovement.objects.filter(supply=sal).order_by("created_at")
    assert (salida.tipo, salida.cantidad, salida.cantidad_anterior, salida.cantidad_nueva) == (
        StockMovement.Tipo.SALIDA,
        Decimal("2.5"),
        Decimal("10"),
        Decimal("7.5"),
    )
    assert salida.reason == StockMovement.StockReason.AJUSTE_MANUAL
    assert (entrada.tipo, entrada.cantidad) == (StockMovement.Tipo.ENTRADA, Decimal("1.5"))


@pytest.mark.django_db
def test_ajuste_offline_negativo_se_rechaza(tenant):
    admin = _user(tenant)
    sal = _supply(tenant, "10")

    data = _push(admin, supplies=[{"id": str(sal.pk), "quantity": "-1", "version": 1}])

    assert "quantity" in _rejected(data, sal.pk)["errors"]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("10")
    assert sal.version == 1
    assert not StockMovement.objects.exists()
