"""Todo campo de negocio es obligatorio al crear (menos notas y vínculos opcionales
por diseño), y las cantidades aceptan decimales (0.5, 1.25, hasta 3 decimales)."""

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
from finance.models import LossRecord, Purchase, Supplier
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool
from production.models import ProductionBatch
from tests.test_cost_required_on_create import (
    _animal,
    _batch,
    _crop,
    _supply,
    _tool,
    _vaccine,
)

pytestmark = pytest.mark.no_default_costs

SYNC_URL = "/api/v1/sync/"


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Campos", plan="enterprise")
    facility = Facility.objects.create(tenant=tenant, name="Sede A")
    # From Profesional a supply's supplier comes from the Finanzas catalog.
    Supplier.objects.create(tenant=tenant, name="Agro")
    admin = User.objects.create_user(
        email="a@campos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        position="Veterinario",
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {"tenant": tenant, "facility": facility, "client": client, "admin": admin}


def _supplier(w, **extra):
    return {
        "name": "Agro S.A.",
        "nit": "900123456-8",
        "contact_name": "Ana",
        "phone": "3001234567",
        "email": "ana@agro.com",
        "address": "Calle 1",
        **extra,
    }


def _purchase(w, supplier, **extra):
    return {
        "supplier": str(supplier.id),
        "facility": str(w["facility"].id),
        "date": "2026-01-10",
        "invoice_number": "F-1",
        "items": [{"description": "Sal", "quantity": "1.25", "unit_cost": "10"}],
        **extra,
    }


def _loss(w, **extra):
    return {
        "cause": "mortalidad",
        "estimated_value": "1000",
        "occurred_at": "2026-01-10",
        "facility": str(w["facility"].id),
        "quantity": "0.5",
        **extra,
    }


def _drop(body, field):
    return {k: v for k, v in body.items() if k != field}


# (url, builder, campo que antes era opcional, modelo)
REQUIRED = [
    ("/api/v1/crops/", _crop, "variety", Crop),
    ("/api/v1/crops/", _crop, "name", Crop),
    ("/api/v1/crops/", _crop, "location", Crop),
    ("/api/v1/inventory/supplies/", _supply, "quantity", Supply),
    ("/api/v1/inventory/supplies/", _supply, "min_quantity", Supply),
    ("/api/v1/inventory/supplies/", _supply, "min_quantity", Supply),
    ("/api/v1/inventory/tools/", _tool, "last_maintenance", Tool),
    ("/api/v1/production/batches/", _batch, "hours_worked", ProductionBatch),
]


def _full(world, builder):
    body = builder(world)
    extras = {
        "variety": "Criolla",
        "name": "Maíz",
        "location": "Lote 1",
        "quantity": "10",
        "min_quantity": "1",
        "supplier": "Agro",
        "last_purchase": "2026-01-01",
        "last_maintenance": "2026-01-01",
        "hours_worked": "0",
    }
    return {**extras, **body}


@pytest.mark.django_db
class TestRequiredOnCreate:
    @pytest.mark.parametrize(("url", "build", "field", "model"), REQUIRED)
    def test_missing_field_is_refused(self, world, url, build, field, model):
        resp = world["client"].post(url, _drop(_full(world, build), field), format="json")
        assert resp.status_code == 400, resp.data
        assert field in resp.data["errors"]
        assert "obligatorio" in resp.data["errors"][field][0]
        assert model.objects.count() == 0

    @pytest.mark.parametrize(("url", "build", "field", "model"), REQUIRED)
    def test_blank_string_is_refused(self, world, url, build, field, model):
        resp = world["client"].post(url, {**_full(world, build), field: ""}, format="json")
        assert resp.status_code == 400, resp.data
        assert field in resp.data["errors"]

    def test_zero_counts_as_a_value(self, world):
        body = {**_full(world, _supply), "quantity": "0", "min_quantity": "0"}
        assert (
            world["client"].post("/api/v1/inventory/supplies/", body, format="json").status_code
            == 201
        )
        body = {**_full(world, _batch), "hours_worked": "0"}
        assert (
            world["client"].post("/api/v1/production/batches/", body, format="json").status_code
            == 201
        )

    def test_notes_are_optional_everywhere(self, world):
        c = world["client"]
        assert (
            c.post("/api/v1/inventory/supplies/", _full(world, _supply), format="json").status_code
            == 201
        )
        assert (
            c.post("/api/v1/inventory/tools/", _full(world, _tool), format="json").status_code
            == 201
        )
        assert c.post("/api/v1/crops/", _full(world, _crop), format="json").status_code == 201
        assert c.post("/api/v1/animals/", _animal(world), format="json").status_code == 201

    def test_animal_purposes_required_on_create_and_not_clearable(self, world):
        c = world["client"]
        # Missing or empty purposes on create is refused.
        for body in (_drop(_animal(world), "purposes"), {**_animal(world), "purposes": []}):
            resp = c.post("/api/v1/animals/", body, format="json")
            assert resp.status_code == 400, resp.data
            assert "purposes" in resp.data["errors"]
            assert "obligatorio" in resp.data["errors"]["purposes"][0]

        # A legacy animal saved without purposes can still be edited without sending them.
        legacy = Animal.objects.create(
            tenant=world["tenant"],
            facility=world["facility"],
            code="LEG-1",
            name="Vieja",
            type="bovino",
            breed="Holstein",
            sex="hembra",
            purposes=[],
            birth_date=date(2020, 1, 1),
            weight_kg=Decimal("400"),
            location="Potrero 1",
            purchase_price=Decimal("0"),
            acquired_at=date(2020, 1, 1),
        )
        assert (
            c.patch(
                f"/api/v1/animals/{legacy.id}/", {"weight_kg": "410"}, format="json"
            ).status_code
            == 200
        )

        # An animal that already has purposes cannot have them cleared.
        created = c.post("/api/v1/animals/", _animal(world, code="A-2"), format="json")
        assert created.status_code == 201, created.data
        cleared = c.patch(f"/api/v1/animals/{created.data['id']}/", {"purposes": []}, format="json")
        assert cleared.status_code == 400, cleared.data
        assert "purposes" in cleared.data["errors"]

    def test_supplier_fields(self, world):
        c = world["client"]
        for field in ("nit", "contact_name", "phone", "email", "address"):
            resp = c.post(
                "/api/v1/finance/suppliers/", _drop(_supplier(world), field), format="json"
            )
            assert resp.status_code == 400, field
            assert field in resp.data["errors"]
        assert (
            c.post("/api/v1/finance/suppliers/", _supplier(world), format="json").status_code == 201
        )

    def test_purchase_requires_invoice_and_item_description_or_supply(self, world):
        c = world["client"]
        sup = Supplier.objects.create(tenant=world["tenant"], name="P")
        resp = c.post(
            "/api/v1/finance/purchases/",
            _drop(_purchase(world, sup), "invoice_number"),
            format="json",
        )
        assert resp.status_code == 400
        assert "invoice_number" in resp.data["errors"]
        body = _purchase(world, sup, items=[{"quantity": "1", "unit_cost": "5"}])
        resp = c.post("/api/v1/finance/purchases/", body, format="json")
        assert resp.status_code == 400, resp.data
        # Con un insumo del inventario, la descripción no hace falta.
        supply = Supply.objects.create(
            tenant=world["tenant"], facility=world["facility"], name="S", category="otro", unit="u"
        )
        body = _purchase(
            world, sup, items=[{"supply": str(supply.id), "quantity": "1", "unit_cost": "5"}]
        )
        assert c.post("/api/v1/finance/purchases/", body, format="json").status_code == 201

    def test_loss_requires_quantity_but_description_and_links_are_optional(self, world):
        c = world["client"]
        resp = c.post("/api/v1/finance/losses/", _drop(_loss(world), "quantity"), format="json")
        assert resp.status_code == 400
        assert "quantity" in resp.data["errors"]
        assert c.post("/api/v1/finance/losses/", _loss(world), format="json").status_code == 201

    def test_vaccine_dose_and_unit(self, world):
        animal = Animal.objects.create(
            tenant=world["tenant"],
            code="V",
            name="V",
            type="bovino",
            breed="x",
            birth_date=date(2024, 1, 1),
            weight_kg=1,
            location="x",
            purchase_price=0,
        )
        base = {**_vaccine(world, animal), "dose": "2", "unit": "ml"}
        for field in ("dose", "unit"):
            resp = world["client"].post(
                "/api/v1/health/vaccines/", _drop(base, field), format="json"
            )
            assert resp.status_code == 400, field
            assert field in resp.data["errors"]
        assert (
            world["client"].post("/api/v1/health/vaccines/", base, format="json").status_code == 201
        )

    def test_legacy_rows_with_empty_fields_stay_editable(self, world):
        t, f = world["tenant"], world["facility"]
        supply = Supply.objects.create(tenant=t, facility=f, name="S", category="otro", unit="u")
        tool = Tool.objects.create(tenant=t, facility=f, name="T")
        crop = Crop.objects.create(
            tenant=t,
            code="C",
            type="cereales",
            area_hectares=1,
            planting_date=date(2025, 1, 1),
            facility=f,
        )
        sup = Supplier.objects.create(tenant=t, name="Viejo")
        loss = LossRecord.objects.create(
            tenant=t, cause="otro", estimated_value=1, occurred_at=date(2025, 1, 1), facility=f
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
        assert c.patch(f"/api/v1/crops/{crop.id}/", {"note": "n"}, format="json").status_code == 200
        assert (
            c.patch(
                f"/api/v1/finance/suppliers/{sup.id}/", {"notes": "n"}, format="json"
            ).status_code
            == 200
        )
        assert (
            c.patch(
                f"/api/v1/finance/losses/{loss.id}/", {"description": "d"}, format="json"
            ).status_code
            == 200
        )

    def test_a_value_that_exists_cannot_be_emptied(self, world):
        sup = Supplier.objects.create(tenant=world["tenant"], name="S", phone="300")
        resp = world["client"].patch(
            f"/api/v1/finance/suppliers/{sup.id}/", {"phone": ""}, format="json"
        )
        assert resp.status_code == 400
        assert "phone" in resp.data["errors"]

    @pytest.mark.no_default_costs
    def test_a_supply_with_no_purchase_on_record_is_accepted(self, world):
        # Stock already on the farm: no supplier and no last purchase yet.
        body = _drop(_drop(_full(world, _supply), "supplier"), "last_purchase")
        resp = world["client"].post(
            "/api/v1/inventory/supplies/", {**body, "unit_cost": "0"}, format="json"
        )
        assert resp.status_code == 201, resp.data
        assert resp.data["supplier"] == ""
        assert resp.data["last_purchase"] is None

    def test_import_row_is_rejected_with_a_readable_error(self, world):
        c = world["client"]
        row = _drop(_full(world, _supply), "min_quantity")
        resp = c.post("/api/v1/inventory/supplies/import/", {"records": [row]}, format="json")
        assert resp.status_code == 400
        assert "obligatorio" in resp.data["errors"][0]["detail"]
        crop_row = _drop(_full(world, _crop), "variety")
        resp = c.post("/api/v1/crops/import/", {"records": [crop_row]}, format="json")
        assert resp.status_code == 400
        assert resp.data["errors"][0]["fields"]["variety"] == ["Campo 'Variedad' es requerido"]

    def test_sync_push_is_rejected_into_rejections(self, world):
        c = world["client"]
        record = {
            "id": str(uuid.uuid4()),
            "version": 1,
            **_drop(_full(world, _supply), "min_quantity"),
        }
        resp = c.post(SYNC_URL, {"supplies": [record]}, format="json")
        assert resp.data["accepted"] == []
        assert resp.data["rejected"][0]["errors"]["min_quantity"]
        loss = {"id": str(uuid.uuid4()), "version": 1, **_drop(_loss(world), "quantity")}
        resp = c.post(SYNC_URL, {"losses": [loss]}, format="json")
        assert resp.data["rejected"][0]["errors"]["quantity"]
        sup = {"id": str(uuid.uuid4()), "version": 1, **_drop(_supplier(world), "nit")}
        resp = c.post(SYNC_URL, {"suppliers": [sup]}, format="json")
        assert resp.data["rejected"][0]["errors"]["nit"]


@pytest.mark.django_db
class TestDecimalQuantities:
    def _supply_id(self, world, quantity="2", name=None):
        resp = world["client"].post(
            "/api/v1/inventory/supplies/",
            {**_full(world, _supply), "quantity": quantity, **({"name": name} if name else {})},
            format="json",
        )
        assert resp.status_code == 201, resp.data
        return resp.data["id"]

    def test_supply_quantity_and_min_accept_decimals(self, world):
        resp = world["client"].post(
            "/api/v1/inventory/supplies/",
            {**_full(world, _supply), "quantity": "1.25", "min_quantity": "0.5"},
            format="json",
        )
        assert resp.status_code == 201
        assert Decimal(resp.data["quantity"]) == Decimal("1.25")
        assert Decimal(resp.data["min_quantity"]) == Decimal("0.5")

    def test_more_than_three_decimals_are_refused(self, world):
        sid = self._supply_id(world)
        resp = world["client"].post(
            f"/api/v1/inventory/supplies/{sid}/adjust-stock/",
            {"tipo": "entrada", "cantidad": "0.0001"},
            format="json",
        )
        assert resp.status_code == 400
        assert "cantidad" in resp.data["errors"]

    def test_adjust_and_decrease_with_decimals(self, world):
        sid = self._supply_id(world, "2")
        c = world["client"]
        resp = c.post(
            f"/api/v1/inventory/supplies/{sid}/adjust-stock/",
            {"tipo": "entrada", "cantidad": "0.25"},
            format="json",
        )
        assert resp.status_code == 200
        resp = c.post(
            f"/api/v1/inventory/supplies/{sid}/decrease-stock/",
            {"quantity": "0.5", "reason": "ajuste_manual"},
            format="json",
        )
        assert resp.status_code == 200, resp.data
        assert Supply.objects.get(pk=sid).quantity == Decimal("1.750")
        # Sin deriva de coma flotante: 0.1 + 0.2 consumidos de 0.3 dejan exactamente 0.
        sid2 = self._supply_id(world, "0.3", name="Sal decimal")
        for q in ("0.1", "0.2"):
            r = c.post(
                f"/api/v1/inventory/supplies/{sid2}/decrease-stock/",
                {"quantity": q, "reason": "ajuste_manual"},
                format="json",
            )
            assert r.status_code == 200, r.data
        assert Supply.objects.get(pk=sid2).quantity == Decimal("0")

    def test_decrease_insufficient_with_decimals(self, world):
        sid = self._supply_id(world, "0.5")
        resp = world["client"].post(
            f"/api/v1/inventory/supplies/{sid}/decrease-stock/",
            {"quantity": "0.75", "reason": "ajuste_manual"},
            format="json",
        )
        assert resp.status_code == 400
        assert resp.data["available"] == 0.5
        assert resp.data["requested"] == 0.75

    def test_batch_consumes_fractional_supplies_by_rest(self, world):
        sid = self._supply_id(world, "2")
        body = {
            **_batch(world),
            "hours_worked": "1.5",
            "quantity": "1.25",
            "supplies_used": [
                {"name": "Sal", "quantity": 0.5, "unit": "kg", "supply_id": sid},
                {"name": "Sal", "quantity": 0.25, "unit": "kg", "supply_id": sid},
            ],
        }
        resp = world["client"].post("/api/v1/production/batches/", body, format="json")
        assert resp.status_code == 201, resp.data
        assert Decimal(resp.data["quantity"]) == Decimal("1.25")
        assert Supply.objects.get(pk=sid).quantity == Decimal("1.250")
        moves = StockMovement.objects.filter(supply_id=sid, reason="Producción registrada")
        assert sorted(m.cantidad for m in moves) == [Decimal("0.250"), Decimal("0.500")]

    def test_batch_insufficient_when_the_sum_of_fractions_exceeds_stock(self, world):
        sid = self._supply_id(world, "0.5")
        body = {
            **_batch(world),
            "hours_worked": "0",
            "supplies_used": [
                {"name": "Sal", "quantity": 0.3, "unit": "kg", "supply_id": sid},
                {"name": "Sal", "quantity": 0.3, "unit": "kg", "supply_id": sid},
            ],
        }
        resp = world["client"].post("/api/v1/production/batches/", body, format="json")
        assert resp.status_code == 400
        assert resp.data["insufficient_supplies"][0]["requested"] == 0.6, resp.data

    def test_supplies_used_rejects_more_than_three_decimals(self, world):
        sid = self._supply_id(world, "2")
        body = {
            **_batch(world),
            "supplies_used": [{"name": "Sal", "quantity": 0.1234, "unit": "kg", "supply_id": sid}],
        }
        resp = world["client"].post("/api/v1/production/batches/", body, format="json")
        assert resp.status_code == 400

    def test_batch_consumes_fractional_supplies_by_sync(self, world):
        sid = self._supply_id(world, "2")
        record = {
            "id": str(uuid.uuid4()),
            "version": 1,
            **_batch(world),
            "hours_worked": "0",
            "supplies_used": [{"name": "Sal", "quantity": 1.25, "unit": "kg", "supply_id": sid}],
        }
        resp = world["client"].post(SYNC_URL, {"production_batches": [record]}, format="json")
        assert resp.data["accepted"] == [record["id"]], resp.data
        assert Supply.objects.get(pk=sid).quantity == Decimal("0.750")

    def test_vaccine_discounts_a_fractional_quantity(self, world):
        sid = self._supply_id(world, "1")
        animal = Animal.objects.create(
            tenant=world["tenant"],
            code="V2",
            name="V",
            facility=world["facility"],
            type="bovino",
            breed="x",
            birth_date=date(2024, 1, 1),
            weight_kg=1,
            location="x",
            purchase_price=0,
        )
        body = {
            **_vaccine(world, animal),
            "dose": "2",
            "unit": "ml",
            "supply_used": sid,
            "quantity_used": "0.125",
        }
        resp = world["client"].post("/api/v1/health/vaccines/", body, format="json")
        assert resp.status_code == 201, resp.data
        assert Supply.objects.get(pk=sid).quantity == Decimal("0.875")
        assert VaccineRecord.objects.get(pk=resp.data["id"]).quantity_used == Decimal("0.125")

    def test_purchase_item_and_loss_quantities(self, world):
        sup = Supplier.objects.create(tenant=world["tenant"], name="P")
        resp = world["client"].post(
            "/api/v1/finance/purchases/", _purchase(world, sup), format="json"
        )
        assert resp.status_code == 201, resp.data
        purchase = Purchase.objects.get(pk=resp.data["id"])
        assert purchase.total_amount == Decimal("12.50")
        loss = world["client"].post(
            "/api/v1/finance/losses/", _loss(world, quantity="0.5"), format="json"
        )
        assert loss.status_code == 201
        assert Decimal(loss.data["quantity"]) == Decimal("0.5")

    def test_fractional_stock_is_valued_in_the_summary(self, world):
        world["tenant"].plan = "semilla"
        world["tenant"].save()
        self._supply_id(world, "0.5")  # 0.5 x 1500
        data = world["client"].get("/api/v1/finance/summary/").data
        assert data["valor_inventario"] == 750.0
        # The initial stock is an asset: buying it is not an expense.
        assert data["gastos"]["insumos"] == 0.0
