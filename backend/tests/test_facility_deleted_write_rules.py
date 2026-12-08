"""Escrituras hacia una sede con borrado suave.

Las lecturas ya tratan una sede eliminada como inexistente (`?facility=` responde
400 "Sede no encontrada." y `GET /facilities/` no la lista), pero `PermittedFacilityField`
la aceptaba al escribir: un registro creado o movido a ella quedaba huérfano, fuera
de cualquier vista por sede.

La regla que fijan estos tests, igual en todos los módulos con sede
(animales, cultivos, lotes, insumos, herramientas, compras y pérdidas):

- Crear un registro con una sede eliminada, o moverlo a ella, es un 400 por campo
  (`errors.facility`).
- Un registro que ya tenía esa sede cuando se eliminó la conserva: el borrado
  suave no toca los registros, y un PUT (o el outbox de `/sync/`) que reenvía el
  registro entero manda de vuelta la misma sede. Eso se admite; de lo contrario el
  registro quedaría imposible de editar hasta moverlo a otra sede.
- Salir de la sede eliminada (a una viva o a ninguna) siempre se puede.
- La regla de permiso corre antes: quien no tiene la sede no se entera de si está
  eliminada.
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
from facilities.models import Facility, UserFacilityPermission
from facilities.services import (
    FACILITY_DELETED_MSG,
    FACILITY_NOT_PERMITTED_MSG,
    FACILITY_REQUIRED_MSG,
)
from finance.models import LossRecord, Purchase, PurchaseItem, Supplier
from inventory.models import Supply, Tool
from production.models import ProductionBatch

pytestmark = pytest.mark.no_default_facility

ANIMALS_URL = "/api/v1/animals/"
CROPS_URL = "/api/v1/crops/"
BATCHES_URL = "/api/v1/production/batches/"
SUPPLIES_URL = "/api/v1/inventory/supplies/"
TOOLS_URL = "/api/v1/inventory/tools/"
PURCHASES_URL = "/api/v1/finance/purchases/"
LOSSES_URL = "/api/v1/finance/losses/"
SYNC_URL = "/api/v1/sync/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


# ── Registros existentes: `make(tenant, code, facility)` ────────────────────


def _animal(tenant, code, facility=None):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2021, 3, 1),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal("1500000.00"),
        facility=facility,
    )


def _crop(tenant, code, facility=None):
    return Crop.objects.create(
        tenant=tenant,
        code=code,
        type="bebidas",
        variety="Criollo",
        area_hectares=Decimal("2.00"),
        planting_date=date(2025, 3, 1),
        facility=facility,
    )


def _batch(tenant, code, facility=None):
    return ProductionBatch.objects.create(
        tenant=tenant,
        batch_code=code,
        product_type="leche",
        quantity=Decimal("100.00"),
        unit="L",
        sale_price=Decimal("5.00"),
        date=date(2026, 1, 10),
        facility=facility,
    )


def _supply(tenant, code, facility=None):
    return Supply.objects.create(
        tenant=tenant,
        code=code,
        name=f"Insumo {code}",
        category="alimento",
        quantity=Decimal("10.00"),
        min_quantity=Decimal("1.00"),
        unit="kg",
        unit_cost=Decimal("2.00"),
        facility=facility,
    )


def _tool(tenant, code, facility=None):
    return Tool.objects.create(
        tenant=tenant,
        code=code,
        name=f"Herramienta {code}",
        purchase_cost=Decimal("50.00"),
        facility=facility,
    )


def _purchase(tenant, code, facility=None):
    purchase = Purchase.objects.create(
        tenant=tenant,
        supplier=Supplier.objects.filter(tenant=tenant).first(),
        facility=facility,
        date=date(2026, 1, 10),
        invoice_number=code,
    )
    PurchaseItem.objects.create(
        tenant=tenant,
        purchase=purchase,
        description="Sal",
        quantity=Decimal("1.00"),
        unit_cost=Decimal("100.00"),
        subtotal=Decimal("100.00"),
    )
    return purchase


def _loss(tenant, code, facility=None):
    return LossRecord.objects.create(
        tenant=tenant,
        facility=facility,
        cause=LossRecord.Cause.MORTALIDAD,
        description=code,
        estimated_value=Decimal("100.00"),
        occurred_at=date(2026, 1, 10),
    )


# ── Cuerpos de POST/PUT: `body(world, code, **extra)` ───────────────────────


def _animal_body(world, code, **extra):
    return {
        "code": code,
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-03-01",
        "weight_kg": "400.00",
        "location": "establo",
        "purchase_price": "1500000.00",
        **extra,
    }


def _crop_body(world, code, **extra):
    return {
        "code": code,
        "type": "bebidas",
        "variety": "Criollo",
        "area_hectares": "2.00",
        "planting_date": "2025-03-01",
        **extra,
    }


def _batch_body(world, code, **extra):
    # `batch_code` lo genera el servidor: el código solo sirve a los demás módulos.
    return {
        "date": "2026-01-10",
        "product_type": "leche",
        "quantity": "10.00",
        "unit": "L",
        **extra,
    }


def _supply_body(world, code, **extra):
    return {
        "code": code,
        "name": f"Insumo {code}",
        "category": "alimento",
        "quantity": "10.00",
        "min_quantity": "1.00",
        "unit": "kg",
        "unit_cost": "2.00",
        **extra,
    }


def _tool_body(world, code, **extra):
    return {"code": code, "name": f"Herramienta {code}", "purchase_cost": "50.00", **extra}


def _purchase_body(world, code, **extra):
    return {
        "supplier": str(world["supplier"].pk),
        "date": "2026-01-10",
        "invoice_number": code,
        "items": [{"description": "Sal", "quantity": "1.00", "unit_cost": "100.00"}],
        **extra,
    }


def _loss_body(world, code, **extra):
    return {
        "cause": "mortalidad",
        "description": code,
        "estimated_value": "100.00",
        "occurred_at": "2026-01-10",
        **extra,
    }


# Un módulo por fila: URL, cuerpo del POST/PUT, cómo crear un registro existente,
# el modelo (para contar y releer) y un campo inocuo que el PATCH puede tocar.
MODULES = {
    "animals": (ANIMALS_URL, _animal_body, _animal, Animal, {"name": "Renombrado"}),
    "crops": (CROPS_URL, _crop_body, _crop, Crop, {"variety": "Trinitario"}),
    "batches": (BATCHES_URL, _batch_body, _batch, ProductionBatch, {"notes": "Nota nueva"}),
    "supplies": (SUPPLIES_URL, _supply_body, _supply, Supply, {"name": "Renombrado"}),
    "tools": (TOOLS_URL, _tool_body, _tool, Tool, {"name": "Renombrada"}),
    "purchases": (PURCHASES_URL, _purchase_body, _purchase, Purchase, {"notes": "Nota nueva"}),
    "losses": (LOSSES_URL, _loss_body, _loss, LossRecord, {"description": "Otra causa"}),
}

module = pytest.mark.parametrize("name", list(MODULES))


@pytest.fixture
def world(db):
    """Tenant con una sede viva y otra eliminada, y tres usuarios: un admin sin
    filas de permiso, uno acotado a las dos sedes (la eliminada conserva su fila)
    y otro acotado solo a la viva. Otro tenant con su propia sede eliminada."""
    tenant = Tenant.objects.create(name="Finca Sedes Borradas", plan="enterprise")
    live = Facility.objects.create(tenant=tenant, name="Sede Viva")
    gone = Facility.objects.create(tenant=tenant, name="Sede Eliminada")
    gone.soft_delete()
    supplier = Supplier.objects.create(tenant=tenant, name="Proveedor Único")

    boss = User.objects.create_user(
        email="boss@borradas.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    both = User.objects.create_user(
        email="both@borradas.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    only_live = User.objects.create_user(
        email="live@borradas.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    for user, facility in ((both, live), (both, gone), (only_live, live)):
        UserFacilityPermission.objects.create(tenant=tenant, user=user, facility=facility)

    other = Tenant.objects.create(name="Otra Finca", plan="enterprise")
    alien_gone = Facility.objects.create(tenant=other, name="Sede Ajena Eliminada")
    alien_gone.soft_delete()
    return {
        "tenant": tenant,
        "live": live,
        "gone": gone,
        "supplier": supplier,
        "boss": boss,
        "both": both,
        "only_live": only_live,
        "alien_gone": alien_gone,
    }


def _post(world, user, name, facility, code="NUEVO-1"):
    url, body, *_ = MODULES[name]
    extra = {} if facility is None else {"facility": str(facility.id)}
    return _api(user).post(url, body(world, code, **extra), format="json")


@pytest.mark.django_db
class TestCreatingWithADeletedFacility:
    @module
    def test_is_rejected_on_the_facility_field(self, world, name):
        model = MODULES[name][3]
        resp = _post(world, world["boss"], name, world["gone"])
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_DELETED_MSG]
        assert model.objects.count() == 0

    @module
    def test_a_live_facility_of_the_same_tenant_still_works(self, world, name):
        resp = _post(world, world["boss"], name, world["live"])
        assert resp.status_code == 201, resp.data

    @module
    def test_creating_without_a_facility_is_refused(self, world, name):
        """La sede es obligatoria al crear: `None` ya no es una salida de la sede eliminada
        (ver `test_facility_mandatory.py`)."""
        resp = _post(world, world["boss"], name, None)
        assert resp.status_code == 400, resp.data
        assert resp.data["errors"]["facility"] == [FACILITY_REQUIRED_MSG]

    @module
    def test_a_user_who_holds_the_deleted_facility_is_rejected_too(self, world, name):
        """El permiso sobre la sede no basta: la fila de `UserFacilityPermission`
        sobrevive al borrado suave, pero crear en ella sigue siendo un 400."""
        resp = _post(world, world["both"], name, world["gone"])
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_DELETED_MSG]

    @module
    def test_a_user_without_the_facility_only_hears_it_is_not_permitted(self, world, name):
        """El permiso se comprueba primero: no se le dice a quien no tiene la sede
        que además está eliminada."""
        resp = _post(world, world["only_live"], name, world["gone"])
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]

    @module
    def test_a_deleted_facility_of_another_tenant_is_not_confirmed(self, world, name):
        resp = _post(world, world["boss"], name, world["alien_gone"])
        assert resp.status_code == 400
        assert "facility" in resp.data["errors"]
        assert resp.data["errors"]["facility"] not in (
            [FACILITY_DELETED_MSG],
            [FACILITY_NOT_PERMITTED_MSG],
        )


@pytest.mark.django_db
class TestMovingARecordToADeletedFacility:
    @module
    def test_patch_from_a_live_facility_is_rejected(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["live"])
        resp = _api(world["boss"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["gone"].id)}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_DELETED_MSG]
        record.refresh_from_db()
        assert record.facility_id == world["live"].id

    @module
    def test_put_from_a_live_facility_is_rejected(self, world, name):
        url, body, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["live"])
        resp = _api(world["boss"]).put(
            f"{url}{record.pk}/",
            body(world, "EXISTE-1", facility=str(world["gone"].id)),
            format="json",
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_DELETED_MSG]
        record.refresh_from_db()
        assert record.facility_id == world["live"].id

    @module
    def test_patch_from_no_facility_is_rejected(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=None)
        resp = _api(world["boss"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["gone"].id)}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_DELETED_MSG]
        record.refresh_from_db()
        assert record.facility_id is None


@pytest.mark.django_db
class TestARecordKeepsTheFacilityItAlreadyHad:
    """El registro ya estaba en la sede cuando se eliminó: sigue pudiendo editarse."""

    @module
    def test_put_resending_the_same_deleted_facility_is_accepted(self, world, name):
        url, body, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["gone"])
        resp = _api(world["boss"]).put(
            f"{url}{record.pk}/",
            body(world, "EXISTE-1", facility=str(world["gone"].id)),
            format="json",
        )
        assert resp.status_code == 200, resp.data
        record.refresh_from_db()
        assert record.facility_id == world["gone"].id

    @module
    def test_patch_resending_the_same_deleted_facility_is_accepted(self, world, name):
        url, _, make, _, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["gone"])
        resp = _api(world["boss"]).patch(
            f"{url}{record.pk}/", {**patch, "facility": str(world["gone"].id)}, format="json"
        )
        assert resp.status_code == 200, resp.data
        record.refresh_from_db()
        assert record.facility_id == world["gone"].id
        field, value = next(iter(patch.items()))
        assert getattr(record, field) == value

    @module
    def test_editing_other_fields_without_sending_the_facility(self, world, name):
        url, _, make, _, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["gone"])
        resp = _api(world["boss"]).patch(f"{url}{record.pk}/", patch, format="json")
        assert resp.status_code == 200, resp.data
        record.refresh_from_db()
        assert record.facility_id == world["gone"].id

    @module
    def test_a_user_who_holds_the_deleted_facility_can_resend_it_too(self, world, name):
        """Mismo PUT con un usuario acotado: pasa la regla de permiso y la del
        borrado, porque el registro ya estaba ahí."""
        url, body, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["gone"])
        resp = _api(world["both"]).put(
            f"{url}{record.pk}/",
            body(world, "EXISTE-1", facility=str(world["gone"].id)),
            format="json",
        )
        assert resp.status_code == 200, resp.data

    @module
    def test_it_can_leave_for_a_live_facility_but_not_for_none(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["gone"])
        client = _api(world["boss"])

        resp = client.patch(
            f"{url}{record.pk}/", {"facility": str(world["live"].id)}, format="json"
        )
        assert resp.status_code == 200, resp.data
        record.refresh_from_db()
        assert record.facility_id == world["live"].id

        record.facility = world["gone"]
        record.save(update_fields=["facility"])
        # La sede es obligatoria: salir de la eliminada hacia ninguna ya no se puede.
        resp = client.patch(f"{url}{record.pk}/", {"facility": None}, format="json")
        assert resp.status_code == 400, resp.data
        assert resp.data["errors"]["facility"] == [FACILITY_REQUIRED_MSG]
        record.refresh_from_db()
        assert record.facility_id == world["gone"].id

    @module
    def test_once_it_has_left_it_cannot_go_back(self, world, name):
        """La excepción es sobre la sede que el registro tiene ahora, no sobre la
        que tuvo: volver a una sede eliminada es elegirla de nuevo."""
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["gone"])
        client = _api(world["boss"])
        assert (
            client.patch(
                f"{url}{record.pk}/", {"facility": str(world["live"].id)}, format="json"
            ).status_code
            == 200
        )
        resp = client.patch(
            f"{url}{record.pk}/", {"facility": str(world["gone"].id)}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_DELETED_MSG]

    @module
    def test_another_records_deleted_facility_does_not_count(self, world, name):
        """Reenviar la sede eliminada de OTRO registro no es reenviar la propia."""
        url, _, make, *_ = MODULES[name]
        make(world["tenant"], "EXISTE-A", facility=world["gone"])
        other = make(world["tenant"], "EXISTE-B", facility=world["live"])
        resp = _api(world["boss"]).patch(
            f"{url}{other.pk}/", {"facility": str(world["gone"].id)}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_DELETED_MSG]


# ── Importes: cada fila pasa por el mismo serializer ────────────────────────


@pytest.mark.django_db
class TestImportsRejectTheDeletedFacility:
    def test_animal_import_names_the_field_with_the_deleted_message(self, world):
        records = [
            _animal_body(world, "IMP-1", facility=str(world["live"].id)),
            _animal_body(world, "IMP-2", facility=str(world["gone"].id)),
        ]
        resp = _api(world["boss"]).post(
            ANIMALS_URL + "import/", {"records": records}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["status"] == "VALIDATION_FAILED"
        assert resp.data["error_rows"] == [2]
        # El texto propio de la sede eliminada, no el "tipo de dato incorrecto" genérico.
        assert resp.data["errors"][0]["fields"]["facility"] == [
            f"Campo 'Sede': {FACILITY_DELETED_MSG}"
        ]
        assert Animal.objects.count() == 0

    def test_production_import_reports_the_row_and_keeps_the_valid_ones(self, world):
        records = [
            _batch_body(world, "x", facility=str(world["live"].id)),
            _batch_body(world, "x", facility=str(world["gone"].id)),
            _batch_body(world, "x", facility=None),
        ]
        resp = _api(world["boss"]).post(
            BATCHES_URL + "import/", {"records": records}, format="json"
        )
        assert resp.status_code == 201
        assert resp.data["created"] == 1
        assert [e["row"] for e in resp.data["errors"]] == [2, 3]
        assert resp.data["errors"][0]["detail"] == FACILITY_DELETED_MSG
        assert resp.data["errors"][1]["detail"] == FACILITY_REQUIRED_MSG

    def test_crop_import_rejects_the_file_like_animals(self, world):
        records = [
            _crop_body(world, "IMP-1", facility=str(world["live"].id)),
            _crop_body(world, "IMP-2", facility=str(world["gone"].id)),
        ]
        resp = _api(world["boss"]).post(CROPS_URL + "import/", {"records": records}, format="json")
        assert resp.status_code == 400
        assert resp.data["error_rows"] == [2]
        assert resp.data["errors"][0]["fields"]["facility"] == [
            f"Campo 'Sede': {FACILITY_DELETED_MSG}"
        ]
        assert Crop.objects.count() == 0

    def test_supply_and_tool_imports_report_the_row_like_production(self, world):
        for url, body in ((SUPPLIES_URL, _supply_body), (TOOLS_URL, _tool_body)):
            records = [
                body(world, "IMP-1", facility=str(world["live"].id)),
                body(world, "IMP-2", facility=str(world["gone"].id)),
            ]
            resp = _api(world["boss"]).post(url + "import/", {"records": records}, format="json")
            assert resp.status_code == 201
            assert resp.data["created"] == 1
            assert [e["row"] for e in resp.data["errors"]] == [2]
            assert resp.data["errors"][0]["detail"] == FACILITY_DELETED_MSG


# ── Push de /sync/: reutiliza los mismos serializers ────────────────────────


def _animal_push(**overrides):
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


def _push(user, **models):
    resp = _api(user).post(SYNC_URL, models, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _rejected(data, record_id):
    return next(r for r in data["rejected"] if r["id"] == str(record_id))


@pytest.mark.django_db
class TestSyncPushWithADeletedFacility:
    def test_a_new_record_for_a_deleted_facility_is_rejected(self, world):
        payload = _animal_push(facility=str(world["gone"].id))
        data = _push(world["boss"], animals=[payload])
        assert data["accepted"] == []
        assert _rejected(data, payload["id"])["errors"]["facility"] == [FACILITY_DELETED_MSG]
        assert not Animal.objects.filter(pk=payload["id"]).exists()

    def test_moving_a_record_to_a_deleted_facility_is_rejected(self, world):
        animal = _animal(world["tenant"], "PUSH-1", facility=world["live"])
        data = _push(
            world["boss"],
            animals=[{"id": str(animal.pk), "facility": str(world["gone"].id), "version": 1}],
        )
        assert _rejected(data, animal.pk)["errors"]["facility"] == [FACILITY_DELETED_MSG]
        animal.refresh_from_db()
        assert animal.facility_id == world["live"].id

    def test_the_outbox_resending_the_same_deleted_facility_is_accepted(self, world):
        """El outbox reenvía el registro entero: la sede que ya tenía no se rechaza."""
        animal = _animal(world["tenant"], "PUSH-2", facility=world["gone"])
        data = _push(
            world["both"],
            animals=[
                {
                    "id": str(animal.pk),
                    "name": "Editado sin conexión",
                    "facility": str(world["gone"].id),
                    "version": 1,
                }
            ],
        )
        assert data["rejected"] == []
        assert data["accepted"] == [str(animal.pk)]
        animal.refresh_from_db()
        assert animal.name == "Editado sin conexión"
        assert animal.facility_id == world["gone"].id
