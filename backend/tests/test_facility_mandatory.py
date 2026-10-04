"""Una sede es obligatoria al escribir registros nuevos.

Ningún módulo operativo crea un registro sin sede: ni por REST, ni por importe
CSV, ni por el push de `/sync/`. Los modelos con `facility` son animales,
cultivos, lotes de producción, insumos, herramientas, compras y pérdidas. Las
vacunas heredan la sede de su animal (no tienen columna propia) y los
proveedores son del tenant entero, así que ninguno de los dos se valida aquí.

Decisión sobre los datos existentes: la regla es solo de escritura nueva.
Un registro anterior sin sede se sigue leyendo y editando sin mandarla; lo que se
rechaza es crear sin sede, y quitarle la sede a un registro que ya la tiene.
"""

import uuid

import pytest

from accounts.models import User
from animals.models import Animal
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility
from facilities.services import (
    FACILITY_REQUIRED_CODE,
    FACILITY_REQUIRED_MSG,
    apply_import_facility,
)
from inventory.models import Supply, Tool
from production.models import ProductionBatch
from tests import test_facility_write_scope as rest
from tests import test_finance_facility_write_scope as fin

pytestmark = pytest.mark.no_default_facility

SYNC_URL = "/api/v1/sync/"

ALL_MODULES = {**rest.MODULES, **{k: v for k, v in fin.MODULES.items()}}


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Sede Obligatoria", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    boss = User.objects.create_user(
        email="boss@obligatoria.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    return {"tenant": tenant, "a": a, "boss": boss}


def _body(world, name, code, **extra):
    url, body, *_ = ALL_MODULES[name]
    if name in fin.MODULES:
        supplier = fin.Supplier.objects.get_or_create(tenant=world["tenant"], name="Prov")[0]
        return url, body(supplier, code, **extra)
    return url, body(code, **extra)


@pytest.mark.django_db
class TestRestCreate:
    @pytest.mark.parametrize("name", list(ALL_MODULES))
    def test_creating_without_a_facility_is_refused(self, world, name):
        url, body = _body(world, name, "SIN-SEDE")
        resp = rest._api(world["boss"]).post(url, body, format="json")
        assert resp.status_code == 400, resp.data
        assert resp.data["detail"] == FACILITY_REQUIRED_MSG
        assert resp.data["errors"]["facility"] == [FACILITY_REQUIRED_MSG]
        assert ALL_MODULES[name][3].objects.count() == 0

    @pytest.mark.parametrize("name", list(ALL_MODULES))
    def test_creating_with_a_null_facility_is_refused(self, world, name):
        url, body = _body(world, name, "NULA", facility=None)
        resp = rest._api(world["boss"]).post(url, body, format="json")
        assert resp.status_code == 400, resp.data
        assert resp.data["errors"]["facility"] == [FACILITY_REQUIRED_MSG]

    @pytest.mark.parametrize("name", list(ALL_MODULES))
    def test_creating_with_a_facility_works(self, world, name):
        url, body = _body(world, name, "CON-SEDE", facility=str(world["a"].id))
        resp = rest._api(world["boss"]).post(url, body, format="json")
        assert resp.status_code == 201, resp.data
        assert str(resp.data["facility"]) == str(world["a"].id)

    def test_message_is_in_spanish_second_person(self):
        assert "Selecciona" in FACILITY_REQUIRED_MSG
        assert "crea tu primera sede" in FACILITY_REQUIRED_MSG


@pytest.mark.django_db
class TestExistingRecordsStayEditable:
    """No se rompen los datos existentes: la regla aplica a escrituras nuevas."""

    def test_patching_a_legacy_record_without_a_facility_works(self, world):
        animal = rest._animal(world["tenant"], "VIEJO-1", facility=None)
        resp = rest._api(world["boss"]).patch(
            f"{rest.ANIMALS_URL}{animal.pk}/", {"name": "Renombrado"}, format="json"
        )
        assert resp.status_code == 200, resp.data
        animal.refresh_from_db()
        assert animal.name == "Renombrado"
        assert animal.facility_id is None

    def test_a_legacy_record_may_keep_a_null_facility(self, world):
        animal = rest._animal(world["tenant"], "VIEJO-2", facility=None)
        resp = rest._api(world["boss"]).patch(
            f"{rest.ANIMALS_URL}{animal.pk}/", {"facility": None}, format="json"
        )
        assert resp.status_code == 200, resp.data

    def test_a_legacy_record_can_be_given_a_facility(self, world):
        animal = rest._animal(world["tenant"], "VIEJO-3", facility=None)
        resp = rest._api(world["boss"]).patch(
            f"{rest.ANIMALS_URL}{animal.pk}/", {"facility": str(world["a"].id)}, format="json"
        )
        assert resp.status_code == 200, resp.data
        animal.refresh_from_db()
        assert animal.facility_id == world["a"].id

    def test_taking_the_facility_away_is_refused(self, world):
        animal = rest._animal(world["tenant"], "NUEVO-1", facility=world["a"])
        resp = rest._api(world["boss"]).patch(
            f"{rest.ANIMALS_URL}{animal.pk}/", {"facility": None}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_REQUIRED_MSG]
        animal.refresh_from_db()
        assert animal.facility_id == world["a"].id

    def test_patching_other_fields_does_not_need_the_facility(self, world):
        animal = rest._animal(world["tenant"], "NUEVO-2", facility=world["a"])
        resp = rest._api(world["boss"]).patch(
            f"{rest.ANIMALS_URL}{animal.pk}/", {"name": "Otro"}, format="json"
        )
        assert resp.status_code == 200, resp.data


@pytest.mark.django_db
class TestCsvImport:
    def _animal_rows(self, *codes, **extra):
        return [rest._animal_body(c, **extra) for c in codes]

    def test_animals_import_without_a_facility_is_refused(self, world):
        resp = rest._api(world["boss"]).post(
            f"{rest.ANIMALS_URL}import/",
            {"records": self._animal_rows("I-1", "I-2")},
            format="json",
        )
        assert resp.status_code == 400
        assert resp.data["status"] == "VALIDATION_FAILED"
        assert resp.data["error_count"] == 2
        assert "Sede" in str(resp.data["errors"][0]["fields"]["facility"])
        assert Animal.objects.count() == 0

    def test_animals_import_with_a_row_facility_works(self, world):
        rows = self._animal_rows("I-3", facility=str(world["a"].id))
        resp = rest._api(world["boss"]).post(
            f"{rest.ANIMALS_URL}import/", {"records": rows}, format="json"
        )
        assert resp.status_code == 201, resp.data
        assert Animal.objects.get().facility_id == world["a"].id

    def test_animals_import_takes_the_facility_of_the_body(self, world):
        resp = rest._api(world["boss"]).post(
            f"{rest.ANIMALS_URL}import/",
            {"facility": str(world["a"].id), "records": self._animal_rows("I-4", "I-5")},
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert Animal.objects.filter(facility=world["a"]).count() == 2

    def test_a_row_facility_wins_over_the_body_one(self, world):
        other = Facility.objects.create(tenant=world["tenant"], name="Sede B")
        rows = self._animal_rows("I-6", facility=str(other.id))
        resp = rest._api(world["boss"]).post(
            f"{rest.ANIMALS_URL}import/",
            {"facility": str(world["a"].id), "records": rows},
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert Animal.objects.get().facility_id == other.id

    def test_crops_import_without_a_facility_is_refused(self, world):
        resp = rest._api(world["boss"]).post(
            f"{rest.CROPS_URL}import/",
            {"records": [rest._crop_body("C-1")]},
            format="json",
        )
        assert resp.status_code == 400
        assert resp.data["status"] == "VALIDATION_FAILED"
        assert Crop.objects.count() == 0

    @pytest.mark.parametrize(
        "url,body,model",
        [
            (f"{rest.SUPPLIES_URL}import/", rest._supply_body, Supply),
            (f"{rest.TOOLS_URL}import/", rest._tool_body, Tool),
            (f"{rest.BATCHES_URL}import/", rest._batch_body, ProductionBatch),
        ],
    )
    def test_other_modules_refuse_an_import_without_a_facility(self, world, url, body, model):
        resp = rest._api(world["boss"]).post(url, {"records": [body("X-1")]}, format="json")
        assert resp.status_code == 400, resp.data
        assert resp.data["created"] == 0
        assert FACILITY_REQUIRED_MSG in resp.data["errors"][0]["detail"]
        assert model.objects.count() == 0

    @pytest.mark.parametrize(
        "url,body,model",
        [
            (f"{rest.SUPPLIES_URL}import/", rest._supply_body, Supply),
            (f"{rest.TOOLS_URL}import/", rest._tool_body, Tool),
            (f"{rest.BATCHES_URL}import/", rest._batch_body, ProductionBatch),
        ],
    )
    def test_other_modules_import_with_the_body_facility(self, world, url, body, model):
        resp = rest._api(world["boss"]).post(
            url,
            {"facility": str(world["a"].id), "records": [body("X-2")]},
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert model.objects.get().facility_id == world["a"].id

    def test_apply_import_facility_does_not_mutate_the_input(self):
        rows = [{"code": "A"}, {"code": "B", "facility": "x"}, "no es un dict"]
        out = apply_import_facility(rows, "f1")
        assert out[0]["facility"] == "f1" and out[1]["facility"] == "x" and out[2] == rows[2]
        assert "facility" not in rows[0]
        assert apply_import_facility(rows, None) is rows


@pytest.mark.django_db
class TestSyncPush:
    def _push(self, user, **models):
        resp = rest._api(user).post(SYNC_URL, models, format="json")
        assert resp.status_code == 200, resp.content
        return resp.json()

    def _animal(self, **extra):
        body = rest._animal_body(f"S-{uuid.uuid4().hex[:5]}", **extra)
        return {"id": str(uuid.uuid4()), "version": 1, **body}

    def test_a_push_creating_without_a_facility_is_rejected(self, world):
        record = self._animal()
        data = self._push(world["boss"], animals=[record])
        assert data["accepted"] == []
        rejected = next(r for r in data["rejected"] if r["id"] == record["id"])
        assert rejected["detail"] == FACILITY_REQUIRED_MSG
        assert rejected["code"] == FACILITY_REQUIRED_CODE
        assert rejected["errors"]["facility"] == [FACILITY_REQUIRED_MSG]
        assert not Animal.objects.exists()

    def test_a_push_with_a_null_facility_is_rejected(self, world):
        record = self._animal(facility=None)
        data = self._push(world["boss"], animals=[record])
        assert data["accepted"] == []
        assert data["rejected"][0]["code"] == FACILITY_REQUIRED_CODE

    def test_a_push_with_a_facility_is_accepted(self, world):
        record = self._animal(facility=str(world["a"].id))
        data = self._push(world["boss"], animals=[record])
        assert data["accepted"] == [record["id"]]
        assert Animal.objects.get().facility_id == world["a"].id

    def test_one_rejected_record_does_not_stop_the_rest(self, world):
        bad = self._animal()
        good = self._animal(facility=str(world["a"].id))
        data = self._push(world["boss"], animals=[bad, good])
        assert data["accepted"] == [good["id"]]
        assert [r["id"] for r in data["rejected"]] == [bad["id"]]

    def test_the_outbox_resending_a_legacy_record_is_accepted(self, world):
        animal = rest._animal(world["tenant"], "VIEJO-S", facility=None)
        data = self._push(
            world["boss"],
            animals=[{"id": str(animal.pk), "name": "Editado offline", "version": animal.version}],
        )
        assert data["rejected"] == []
        animal.refresh_from_db()
        assert animal.name == "Editado offline"
