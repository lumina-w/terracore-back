"""El costo de cada módulo operativo es obligatorio al crear.

Cultivos (siembra y mantenimiento), animales (precio y fecha de adquisición),
insumos (costo unitario), herramientas (compra y mantenimiento), salud
(tratamiento) y producción (costo y precio de venta): sin ellos un alta es un 400
por campo, por REST, por importe y por el push de `/sync/`. El `0` vale ("sin
costo"). Solo rige al crear: un registro anterior con el costo en `null` se lee y
se edita sin mandarlo, igual que la sede obligatoria.
"""

import uuid
from datetime import date

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

pytestmark = pytest.mark.no_default_costs

SYNC_URL = "/api/v1/sync/"


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Costos", plan="profesional")
    facility = Facility.objects.create(tenant=tenant, name="Sede A")
    admin = User.objects.create_user(
        email="a@costos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        position="Veterinario",
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {"tenant": tenant, "facility": facility, "client": client, "admin": admin}


def _animal(w, **extra):
    return {
        "code": "A-1",
        "name": "Lola",
        "type": "bovino",
        "breed": "Holstein",
        "sex": "hembra",
        "purposes": ["leche"],
        "birth_date": "2024-01-10",
        "weight_kg": "300",
        "location": "Potrero 1",
        "facility": str(w["facility"].id),
        "purchase_price": "1000000",
        "acquired_at": "2024-02-01",
        **extra,
    }


def _crop(w, **extra):
    return {
        "code": "CUL-1",
        "type": "cereales",
        "name": "Maíz",
        "location": "Lote 1",
        "area_hectares": "2",
        "planting_date": "2026-01-10",
        "facility": str(w["facility"].id),
        "planting_cost": "500000",
        "maintenance_cost": "200000",
        "variety": "Criolla",
        **extra,
    }


def _supply(w, **extra):
    return {
        "name": "Sal",
        "category": "alimento",
        "quantity": "10",
        "unit": "kg",
        "facility": str(w["facility"].id),
        "unit_cost": "1500",
        "min_quantity": "1",
        "supplier": "",
        "location": "Bodega",
        "last_purchase": "2026-01-01",
        **extra,
    }


def _tool(w, **extra):
    return {
        "name": "Pala",
        "facility": str(w["facility"].id),
        "purchase_cost": "80000",
        "maintenance_cost": "5000",
        "last_maintenance": "2026-01-01",
        **extra,
    }


def _batch(w, **extra):
    return {
        "date": "2026-01-10",
        "product_type": "leche",
        "quantity": "100",
        "unit": "L",
        "facility": str(w["facility"].id),
        "cost": "30000",
        "sale_price": "2000",
        "hours_worked": "0",
        **extra,
    }


def _vaccine(w, animal, **extra):
    return {
        "animal": str(animal.id),
        "vaccine_name": "Aftosa",
        "applied_at": "2026-01-10T08:00:00-05:00",
        "expires_at": "2027-01-10",
        "treatment_cost": "25000",
        "dose": "2",
        "unit": "ml",
        "result": "exitoso",
        "event_type": "vacunacion",
        "responsible": str(w["admin"].id),
        "hours_worked": "1",
        **extra,
    }


def _drop(body, field):
    return {k: v for k, v in body.items() if k != field}


# (url, body builder, campo obligatorio, modelo)
CASES = [
    ("/api/v1/crops/", _crop, "planting_cost", Crop),
    ("/api/v1/crops/", _crop, "maintenance_cost", Crop),
    ("/api/v1/animals/", _animal, "purchase_price", Animal),
    ("/api/v1/animals/", _animal, "acquired_at", Animal),
    ("/api/v1/inventory/supplies/", _supply, "unit_cost", Supply),
    ("/api/v1/inventory/tools/", _tool, "purchase_cost", Tool),
    ("/api/v1/inventory/tools/", _tool, "maintenance_cost", Tool),
    ("/api/v1/production/batches/", _batch, "cost", ProductionBatch),
    ("/api/v1/production/batches/", _batch, "sale_price", ProductionBatch),
]


@pytest.mark.django_db
class TestRestCreate:
    @pytest.mark.parametrize(("url", "build", "field", "model"), CASES)
    def test_missing_field_is_refused(self, world, url, build, field, model):
        resp = world["client"].post(url, _drop(build(world), field), format="json")
        assert resp.status_code == 400, resp.data
        assert field in resp.data["errors"]
        assert model.objects.count() == 0

    @pytest.mark.parametrize(("url", "build", "field", "model"), CASES)
    def test_null_field_is_refused(self, world, url, build, field, model):
        resp = world["client"].post(url, build(world, **{field: None}), format="json")
        assert resp.status_code == 400, resp.data
        assert field in resp.data["errors"]

    @pytest.mark.parametrize(
        ("url", "build", "field", "model"), [c for c in CASES if c[2] != "acquired_at"]
    )
    def test_negative_is_refused(self, world, url, build, field, model):
        resp = world["client"].post(url, build(world, **{field: "-1"}), format="json")
        assert resp.status_code == 400, resp.data
        assert field in resp.data["errors"]

    @pytest.mark.parametrize(
        ("url", "build", "field", "model"), [c for c in CASES if c[2] != "acquired_at"]
    )
    def test_zero_is_accepted(self, world, url, build, field, model):
        resp = world["client"].post(url, build(world, **{field: "0"}), format="json")
        assert resp.status_code == 201, resp.data
        assert float(resp.data[field]) == 0.0

    def test_vaccine_cost_required_and_zero_accepted(self, world):
        animal = Animal.objects.create(
            tenant=world["tenant"],
            code="V-1",
            name="V",
            type="bovino",
            breed="x",
            birth_date=date(2024, 1, 1),
            weight_kg=1,
            location="x",
            purchase_price=0,
        )
        url = "/api/v1/health/vaccines/"
        resp = world["client"].post(
            url, _drop(_vaccine(world, animal), "treatment_cost"), format="json"
        )
        assert resp.status_code == 400
        assert "treatment_cost" in resp.data["errors"]
        resp = world["client"].post(url, _vaccine(world, animal, treatment_cost="0"), format="json")
        assert resp.status_code == 201, resp.data

    def test_error_message_explains_zero(self, world):
        resp = world["client"].post(
            "/api/v1/crops/", _drop(_crop(world), "planting_cost"), format="json"
        )
        assert "Escribe 0" in resp.data["errors"]["planting_cost"][0]

    def test_acquired_at_cannot_be_before_birth(self, world):
        resp = world["client"].post(
            "/api/v1/animals/", _animal(world, acquired_at="2023-01-01"), format="json"
        )
        assert resp.status_code == 400
        assert "acquired_at" in resp.data["errors"]


@pytest.mark.django_db
class TestOldRowsStayEditable:
    def test_crop_with_null_costs_can_be_edited_without_them(self, world):
        crop = Crop.objects.create(
            tenant=world["tenant"],
            code="OLD",
            type="cereales",
            area_hectares=1,
            planting_date=date(2025, 1, 1),
            facility=world["facility"],
        )
        resp = world["client"].patch(f"/api/v1/crops/{crop.id}/", {"note": "x"}, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.data["planting_cost"] is None

    def test_null_stays_null_on_explicit_null_but_a_set_cost_cannot_be_cleared(self, world):
        crop = Crop.objects.create(
            tenant=world["tenant"],
            code="OLD2",
            type="cereales",
            area_hectares=1,
            planting_date=date(2025, 1, 1),
            facility=world["facility"],
            planting_cost=10,
        )
        ok = world["client"].patch(
            f"/api/v1/crops/{crop.id}/", {"maintenance_cost": None}, format="json"
        )
        assert ok.status_code == 200
        bad = world["client"].patch(
            f"/api/v1/crops/{crop.id}/", {"planting_cost": None}, format="json"
        )
        assert bad.status_code == 400
        assert "planting_cost" in bad.data["errors"]

    def test_old_supply_tool_batch_animal_edit_without_costs(self, world):
        t, f = world["tenant"], world["facility"]
        supply = Supply.objects.create(tenant=t, facility=f, name="S", category="otro", unit="u")
        tool = Tool.objects.create(tenant=t, facility=f, name="T")
        batch = ProductionBatch.objects.create(
            tenant=t, facility=f, date=date(2026, 1, 1), product_type="leche", quantity=1, unit="L"
        )
        animal = Animal.objects.create(
            tenant=t,
            facility=f,
            code="O",
            name="O",
            type="bovino",
            breed="x",
            birth_date=date(2024, 1, 1),
            weight_kg=1,
            location="x",
            purchase_price=5,
        )
        c = world["client"]
        assert (
            c.patch(
                f"/api/v1/inventory/supplies/{supply.id}/", {"nota": "n"}, format="json"
            ).status_code
            == 200
        )
        assert (
            c.patch(
                f"/api/v1/inventory/tools/{tool.id}/", {"notes": "n"}, format="json"
            ).status_code
            == 200
        )
        assert (
            c.patch(
                f"/api/v1/production/batches/{batch.id}/", {"notes": "n"}, format="json"
            ).status_code
            == 200
        )
        assert (
            c.patch(f"/api/v1/animals/{animal.id}/", {"note": "n"}, format="json").status_code
            == 200
        )


@pytest.mark.django_db
class TestImport:
    @pytest.mark.parametrize(
        ("url", "build", "field", "model"),
        [
            ("/api/v1/crops/import/", _crop, "planting_cost", Crop),
            ("/api/v1/animals/import/", _animal, "acquired_at", Animal),
            ("/api/v1/inventory/supplies/import/", _supply, "unit_cost", Supply),
            ("/api/v1/inventory/tools/import/", _tool, "purchase_cost", Tool),
            ("/api/v1/inventory/tools/import/", _tool, "maintenance_cost", Tool),
            ("/api/v1/production/batches/import/", _batch, "cost", ProductionBatch),
            ("/api/v1/production/batches/import/", _batch, "sale_price", ProductionBatch),
        ],
    )
    def test_import_row_without_the_cost_is_refused(self, world, url, build, field, model):
        row = _drop(build(world), field)
        resp = world["client"].post(url, {"records": [row]}, format="json")
        assert resp.status_code == 400, resp.data
        assert model.objects.count() == 0

    def test_import_accepts_zero(self, world):
        row = _crop(world, planting_cost="0", maintenance_cost="0")
        resp = world["client"].post("/api/v1/crops/import/", {"records": [row]}, format="json")
        assert resp.status_code == 201, resp.data

    def test_import_empty_cost_cell_is_required_error(self, world):
        row = _crop(world, planting_cost="")
        resp = world["client"].post("/api/v1/crops/import/", {"records": [row]}, format="json")
        assert resp.status_code == 400
        assert "planting_cost" in resp.data["errors"][0]["fields"]

    def test_vaccine_import_requires_cost(self, world):
        animal = Animal.objects.create(
            tenant=world["tenant"],
            code="IMP-1",
            name="V",
            type="bovino",
            breed="x",
            birth_date=date(2024, 1, 1),
            weight_kg=1,
            location="x",
            purchase_price=0,
        )
        row = {
            "animal_code": "IMP-1",
            "vaccine_name": "Aftosa",
            "applied_at": "2026-01-10",
            "expires_at": "2027-01-10",
            "result": "exitoso",
            "dose": "2",
            "unit": "ml",
            "event_type": "vacunacion",
            "responsible": str(world["admin"].id),
            "hours_worked": "1",
        }
        url = "/api/v1/health/vaccines/import/"
        resp = world["client"].post(url, {"records": [row]}, format="json")
        assert resp.status_code == 400
        assert "treatment_cost" in resp.data["errors"][0]["fields"]
        resp = world["client"].post(
            url, {"records": [{**row, "treatment_cost": "0"}]}, format="json"
        )
        assert resp.status_code == 201, resp.data
        assert VaccineRecord.objects.get(animal=animal).treatment_cost == 0


@pytest.mark.django_db
class TestSyncPush:
    def _push(self, world, key, record):
        return world["client"].post(SYNC_URL, {key: [record]}, format="json")

    @pytest.mark.parametrize(
        ("key", "build", "field", "model"),
        [
            ("crops", _crop, "planting_cost", Crop),
            ("animals", _animal, "acquired_at", Animal),
            ("supplies", _supply, "unit_cost", Supply),
            ("tools", _tool, "purchase_cost", Tool),
            ("production_batches", _batch, "cost", ProductionBatch),
            ("production_batches", _batch, "sale_price", ProductionBatch),
        ],
    )
    def test_new_record_without_the_cost_is_rejected(self, world, key, build, field, model):
        record = {"id": str(uuid.uuid4()), "version": 1, **_drop(build(world), field)}
        resp = self._push(world, key, record)
        assert resp.status_code == 200, resp.data
        assert resp.data["accepted"] == []
        assert resp.data["rejected"][0]["errors"].get(field), resp.data
        assert model.objects.count() == 0

    def test_new_record_with_zero_is_accepted(self, world):
        record = {"id": str(uuid.uuid4()), "version": 1, **_crop(world, planting_cost="0")}
        resp = self._push(world, "crops", record)
        assert resp.data["accepted"] == [record["id"]]

    def test_update_of_an_old_row_without_the_cost_is_accepted(self, world):
        crop = Crop.objects.create(
            tenant=world["tenant"],
            code="OLD",
            type="cereales",
            area_hectares=1,
            planting_date=date(2025, 1, 1),
            facility=world["facility"],
        )
        resp = self._push(
            world, "crops", {"id": str(crop.id), "version": crop.version, "note": "editado"}
        )
        assert resp.data["accepted"] == [str(crop.id)]
