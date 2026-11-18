"""Finanzas básicas de Semilla: ingresos, gastos por categoría, utilidad, salida de
animales y rentabilidad por cultivo. Cifras del mes en curso, calculadas a mano."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility
from finance.models import LoteCost
from finance.services import current_month_bounds
from inventory.models import StockMovement

SUMMARY = "/api/v1/finance/summary/"
CROP_PROFIT = "/api/v1/finance/crop-profitability/"

TODAY = timezone.localdate()
FIRST, _END = current_month_bounds(TODAY)
LAST_MONTH = FIRST - timedelta(days=1)


def _client(plan="semilla"):
    tenant = Tenant.objects.create(name=f"Finca {plan}", plan=plan)
    facility = Facility.objects.create(tenant=tenant, name="Sede")
    admin = User.objects.create_user(
        email=f"a@{plan}.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return tenant, facility, client


def _animal(facility, code, price, acquired_at, **extra):
    return {
        "code": code,
        "name": code,
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2020-01-01",
        "weight_kg": "300",
        "location": "Potrero",
        "facility": str(facility.id),
        "purchase_price": str(price),
        "acquired_at": acquired_at.isoformat(),
        **extra,
    }


@pytest.fixture
def farm(db):
    tenant, facility, client = _client("semilla")
    fid = str(facility.id)

    # Animales: A1 vivo comprado este mes; A2 comprado el mes pasado y vendido hoy;
    # A3 comprado el mes pasado y muerto hoy.
    # A1 feeds the milk batch below, so it needs a dairy purpose.
    a1 = client.post(
        "/api/v1/animals/",
        _animal(facility, "A1", 1_000_000, FIRST, purposes=["leche"]),
        format="json",
    )
    a2 = client.post(
        "/api/v1/animals/", _animal(facility, "A2", 400_000, LAST_MONTH), format="json"
    )
    a3 = client.post(
        "/api/v1/animals/", _animal(facility, "A3", 300_000, LAST_MONTH), format="json"
    )
    assert a1.status_code == a2.status_code == a3.status_code == 201, (a1.data, a2.data, a3.data)
    sold = client.patch(
        f"/api/v1/animals/{a2.data['id']}/",
        {"exit_reason": "venta", "sale_value": "700000", "exited_at": TODAY.isoformat()},
        format="json",
    )
    assert sold.status_code == 200, sold.data
    dead = client.patch(
        f"/api/v1/animals/{a3.data['id']}/",
        {"exit_reason": "muerte", "sale_value": "0", "exited_at": TODAY.isoformat()},
        format="json",
    )
    assert dead.status_code == 200, dead.data

    # Cultivos: uno sembrado este mes (500k + 200k) y otro el mes pasado (no cuenta).
    crop = client.post(
        "/api/v1/crops/",
        {
            "code": "C1",
            "type": "cereales",
            "area_hectares": "2",
            "planting_date": FIRST.isoformat(),
            "facility": fid,
            "planting_cost": "500000",
            "maintenance_cost": "200000",
        },
        format="json",
    )
    assert crop.status_code == 201, crop.data
    old = client.post(
        "/api/v1/crops/",
        {
            "code": "C0",
            "type": "cereales",
            "area_hectares": "1",
            "planting_date": LAST_MONTH.isoformat(),
            "facility": fid,
            "planting_cost": "100000",
            "maintenance_cost": "0",
        },
        format="json",
    )
    assert old.status_code == 201

    # Insumo: 10 x 1500 = 15.000 de stock inicial.
    supply = client.post(
        "/api/v1/inventory/supplies/",
        {
            "name": "Sal",
            "category": "alimento",
            "quantity": "10",
            "unit": "kg",
            "facility": fid,
            "unit_cost": "1500",
        },
        format="json",
    )
    assert supply.status_code == 201, supply.data

    # Salud: 25.000.
    vacc = client.post(
        "/api/v1/health/vaccines/",
        {
            "animal": a1.data["id"],
            "event_type": "vacunacion",
            "vaccine_name": "Aftosa",
            "responsible": str(User.objects.get(tenant=tenant).id),
            "hours_worked": "0",
            "applied_at": timezone.now().isoformat(),
            "expires_at": (TODAY + timedelta(days=300)).isoformat(),
            "treatment_cost": "25000",
        },
        format="json",
    )
    assert vacc.status_code == 201, vacc.data

    # Producción: 100 L x 2000 = 200.000 de ingreso, costo adicional 30.000 y consume
    # 1 kg de sal (no es un gasto nuevo).
    batch = client.post(
        "/api/v1/production/batches/",
        {
            "date": TODAY.isoformat(),
            "product_type": "leche",
            "quantity": "100",
            "unit": "L",
            "facility": fid,
            # The milk came from A1, which was in the Potrero that day.
            "animals": [a1.data["id"]],
            "location": "Potrero",
            "cost": "30000",
            "sale_price": "2000",
            "supplies_used": [
                {"name": "Sal", "quantity": 1, "unit": "kg", "supply_id": supply.data["id"]}
            ],
        },
        format="json",
    )
    assert batch.status_code == 201, batch.data
    # Revenue is the registered sale of the whole batch: 100 L x 2000 = 200.000.
    sale = client.post(
        "/api/v1/finance/sales/",
        {
            "date": TODAY.isoformat(),
            "facility": fid,
            "batch": batch.data["id"],
            "product": "leche",
            "quantity": "100",
            "unit_price": "2000",
        },
        format="json",
    )
    assert sale.status_code == 201, sale.data
    return {
        "tenant": tenant,
        "facility": facility,
        "client": client,
        "supply": supply.data["id"],
        "crop": crop.data["id"],
        "batch": batch.data["id"],
        "animals": (a1.data["id"], a2.data["id"], a3.data["id"]),
    }


@pytest.mark.django_db
class TestSemillaSummary:
    def test_numbers(self, farm):
        data = farm["client"].get(SUMMARY).data
        assert data["plan_level"] == "semilla"
        assert data["ingresos_produccion"] == 200_000.0
        assert data["ingresos_animales"] == 700_000.0
        assert data["ingresos_mes"] == 900_000.0
        assert data["ingresos_detalle"]["animales"] == 700_000.0
        # Buying the supply is not an expense; the batch's cost (1 kg of salt at
        # 1500 + 30.000) reaches the result as the cost of its 100 units sold.
        assert data["gastos"] == {
            "animales": 1_000_000.0,
            "insumos": 0.0,
            "salud": 25_000.0,
            "cultivos": 700_000.0,
            "produccion": 31_500.0,
            "personal": 0.0,
            "otros": 0.0,
            "total": 1_756_500.0,
        }
        assert data["utilidad_estimada"] == 900_000.0 - 1_756_500.0
        # The batch sale was not collected: cash only has the animal sold on exit.
        assert data["caja"] == {"cobros": 700_000.0, "pagos": 0.0, "neto": 700_000.0}
        assert data["saldos"] == {"por_cobrar": 200_000.0, "por_pagar": 0.0}
        assert data["gastos_salud_mes"] == 25_000.0
        # Patrimonio: el stock que queda (9 kg x 1500) + solo el animal que sigue en el hato.
        assert data["valor_inventario"] == 13_500.0
        assert data["valor_hato"] == 1_000_000.0
        assert data["patrimonio_estimado"] == 1_013_500.0
        assert data["herramientas_aplica"] is False

    def test_batch_consumption_is_cost_not_a_supply_expense(self, farm):
        movements = StockMovement.objects.filter(supply_id=farm["supply"])
        consumption = movements.get(reason=StockMovement.StockReason.PRODUCCION_REGISTRADA)
        assert consumption.unit_cost is None
        data = farm["client"].get(SUMMARY).data
        assert data["gastos"]["insumos"] == 0.0

    def test_stock_entries_are_not_expenses_and_general_consumption_is(self, farm):
        client = farm["client"]
        url = f"/api/v1/inventory/supplies/{farm['supply']}/adjust-stock/"
        entry = client.post(url, {"tipo": "entrada", "cantidad": "4"}, format="json")
        assert entry.status_code == 200
        assert entry.data["movement"]["unit_cost"] == "1500.00"
        assert client.get(SUMMARY).data["gastos"]["insumos"] == 0.0
        # Consuming 2 kg outside a batch or a health event is an expense.
        client.post(url, {"tipo": "salida", "cantidad": "2"}, format="json")
        assert client.get(SUMMARY).data["gastos"]["insumos"] == 3_000.0
        rev = client.post(
            f"/api/v1/inventory/movements/{entry.data['movement']['id']}/reverse/", format="json"
        )
        assert rev.status_code == 201, rev.data
        # Reversing an entry (an exit with its own cost) is not consumption.
        assert client.get(SUMMARY).data["gastos"]["insumos"] == 3_000.0

    def test_deleting_an_animal_removes_its_sale_and_purchase(self, farm):
        sold = farm["animals"][1]
        assert farm["client"].delete(f"/api/v1/animals/{sold}/").status_code == 204
        data = farm["client"].get(SUMMARY).data
        assert data["ingresos_animales"] == 0.0

    def test_calculo_explains_each_category(self, farm):
        calculo = farm["client"].get(SUMMARY).data["calculo"]
        for key in (
            "gastos.animales",
            "gastos.insumos",
            "gastos.salud",
            "gastos.cultivos",
            "gastos.produccion",
            "gastos.total",
            "utilidad_estimada",
        ):
            assert calculo[key]["formula"], key
        assert "Comprarlos no es un gasto" in calculo["gastos.insumos"]["formula"]
        assert "gastos.herramientas" not in calculo

    def test_profesional_counts_supplies_like_semilla(self, db):
        tenant, facility, client = _client("profesional")
        client.post(
            "/api/v1/inventory/supplies/",
            {
                "name": "Sal",
                "category": "alimento",
                "quantity": "10",
                "unit": "kg",
                "facility": str(facility.id),
                "unit_cost": "1500",
            },
            format="json",
        )
        data = client.get(SUMMARY).data
        assert set(data["gastos"]) == {
            "animales",
            "insumos",
            "salud",
            "cultivos",
            "produccion",
            "personal",
            "otros",
            "herramientas",
            "total",
        }
        # The initial stock is an asset, not an expense.
        assert data["gastos"]["insumos"] == 0.0

    def test_statement_persists_new_categories(self, farm):
        client = farm["client"]
        resp = client.get("/api/v1/finance/statements/")
        assert resp.status_code == 200
        row = (resp.data["results"] if isinstance(resp.data, dict) else resp.data)[0]
        assert float(row["animal_expenses"]) == 1_000_000.0
        assert float(row["crop_expenses"]) == 700_000.0
        assert float(row["animal_sales"]) == 700_000.0
        assert float(row["supply_expenses"]) == 0.0
        assert float(row["production_costs"]) == 31_500.0
        assert float(row["receivable"]) == 200_000.0
        assert float(row["cash_in"]) == 700_000.0
        assert float(row["expenses_total"]) == 1_756_500.0


@pytest.mark.django_db
class TestAnimalExit:
    def _patch(self, farm, animal, body):
        return farm["client"].patch(f"/api/v1/animals/{animal}/", body, format="json")

    def test_sale_requires_value_and_date(self, farm):
        a1 = farm["animals"][0]
        resp = self._patch(farm, a1, {"exit_reason": "venta"})
        assert resp.status_code == 400
        assert {"sale_value", "exited_at"} <= set(resp.data["errors"])

    def test_only_a_sale_can_have_a_value(self, farm):
        a1 = farm["animals"][0]
        body = {"exit_reason": "otro", "sale_value": "5", "exited_at": TODAY.isoformat()}
        resp = self._patch(farm, a1, body)
        assert resp.status_code == 400
        assert "sale_value" in resp.data["errors"]

    def test_other_reason_requires_a_note(self, farm):
        a1 = farm["animals"][0]
        body = {"exit_reason": "otro", "sale_value": "0", "exited_at": TODAY.isoformat()}
        resp = self._patch(farm, a1, body)
        assert resp.status_code == 400
        assert "exit_note" in resp.data["errors"]
        resp = self._patch(farm, a1, {**body, "exit_note": "Se donó a la vereda"})
        assert resp.status_code == 200, resp.data
        assert resp.data["exit_note"] == "Se donó a la vereda"

    def test_any_reason_keeps_its_note_and_revert_clears_it(self, farm):
        a1 = farm["animals"][0]
        body = {"exit_reason": "otro", "sale_value": "0", "exited_at": TODAY.isoformat()}
        self._patch(farm, a1, {**body, "exit_note": "Se donó"})
        resp = self._patch(farm, a1, {**body, "exit_reason": "muerte", "exit_note": "Rayo"})
        assert resp.data["exit_note"] == "Rayo"
        resp = self._patch(farm, a1, {**body, "exit_reason": "muerte", "exit_note": ""})
        assert resp.status_code == 200, resp.data
        self._patch(farm, a1, {**body, "exit_note": "Se donó"})
        resp = self._patch(farm, a1, {"exit_reason": None})
        assert resp.data["exit_note"] == ""

    def test_editing_an_old_other_exit_without_note_still_saves(self, farm):
        a1 = Animal.objects.get(pk=farm["animals"][0])
        Animal.objects.filter(pk=a1.pk).update(
            exit_reason="otro", sale_value=0, exited_at=TODAY, exit_note=""
        )
        resp = self._patch(farm, a1.pk, {"weight_kg": "300"})
        assert resp.status_code == 200, resp.data

    def test_fallecido_only_comes_with_a_death_exit(self, farm):
        a1 = farm["animals"][0]
        resp = self._patch(farm, a1, {"health_status": "fallecido"})
        assert resp.status_code == 400
        assert "health_status" in resp.data["errors"]
        body = {"exit_reason": "muerte", "sale_value": "0", "exited_at": TODAY.isoformat()}
        resp = self._patch(farm, a1, {**body, "health_status": "fallecido"})
        assert resp.status_code == 200, resp.data
        assert resp.data["health_status"] == "fallecido"

    def test_an_old_fallecido_animal_still_saves_other_edits(self, farm):
        a1 = Animal.objects.get(pk=farm["animals"][0])
        Animal.objects.filter(pk=a1.pk).update(health_status="fallecido")
        resp = self._patch(farm, a1.pk, {"health_status": "fallecido", "weight_kg": "310"})
        assert resp.status_code == 200, resp.data

    def test_reverting_a_death_gives_back_the_previous_health(self, farm):
        a1 = farm["animals"][0]
        self._patch(farm, a1, {"health_status": "enfermo"})
        body = {"exit_reason": "muerte", "sale_value": "0", "exited_at": TODAY.isoformat()}
        resp = self._patch(farm, a1, body)
        assert resp.data["health_status"] == "fallecido"
        assert resp.data["health_before_exit"] == "enfermo"
        resp = self._patch(farm, a1, {"exit_reason": None})
        assert resp.status_code == 200, resp.data
        assert resp.data["health_status"] == "enfermo"
        assert resp.data["health_before_exit"] == ""

    def test_exit_before_acquisition_is_refused(self, farm):
        a2 = farm["animals"][1]
        resp = self._patch(farm, a2, {"exited_at": (LAST_MONTH - timedelta(days=90)).isoformat()})
        assert resp.status_code == 400
        assert "exited_at" in resp.data["errors"]

    def test_death_marks_the_animal_fallecido(self, farm):
        assert Animal.objects.get(pk=farm["animals"][2]).health_status == "fallecido"

    def test_exit_can_be_reverted(self, farm):
        a2 = farm["animals"][1]
        resp = self._patch(farm, a2, {"exit_reason": None})
        assert resp.status_code == 200, resp.data
        assert resp.data["sale_value"] is None
        assert resp.data["exited_at"] is None
        assert farm["client"].get(SUMMARY).data["ingresos_animales"] == 0.0

    def test_list_filter_by_exit(self, farm):
        c = farm["client"]

        def rows(flag):
            return {r["code"] for r in c.get(f"/api/v1/animals/?exited={flag}").data}

        assert rows("false") == {"A1"}
        assert rows("true") == {"A2", "A3"}

    def test_exit_by_sync_update(self, farm):
        a1 = Animal.objects.get(pk=farm["animals"][0])
        resp = farm["client"].post(
            "/api/v1/sync/",
            {
                "animals": [
                    {
                        "id": str(a1.id),
                        "version": a1.version,
                        "exit_reason": "venta",
                        "sale_value": "50",
                        "exited_at": TODAY.isoformat(),
                    }
                ]
            },
            format="json",
        )
        assert resp.data["accepted"] == [str(a1.id)], resp.data
        assert farm["client"].get(SUMMARY).data["ingresos_animales"] == 700_050.0


@pytest.mark.django_db
class TestLoteCostAndCropProfitability:
    def test_lote_cost_is_manual_cost_plus_supplies(self, farm):
        cost = LoteCost.objects.get(batch_id=farm["batch"])
        assert cost.other_cost == Decimal("30000")
        assert cost.supplies_cost == Decimal("1500")
        assert cost.total_cost == Decimal("31500")
        assert cost.revenue == Decimal("200000")
        assert cost.margin == Decimal("168500")

    def test_crop_profitability(self, farm):
        c = farm["client"]
        resp = c.post(
            "/api/v1/production/batches/",
            {
                "date": TODAY.isoformat(),
                "product_type": "cultivo",
                "crop": farm["crop"],
                "quantity": "100",
                "unit": "kg",
                "facility": str(farm["facility"].id),
                "cost": "0",
                "sale_price": "20000",
                "supplies_used": [
                    {"name": "Sal", "quantity": 2, "unit": "kg", "supply_id": farm["supply"]}
                ],
            },
            format="json",
        )
        assert resp.status_code == 201, resp.data
        sold = c.post(
            "/api/v1/finance/sales/",
            {
                "date": TODAY.isoformat(),
                "facility": str(farm["facility"].id),
                "batch": resp.data["id"],
                "product": "Maíz",
                "quantity": "100",
                "unit_price": "20000",
            },
            format="json",
        )
        assert sold.status_code == 201, sold.data
        # Rentabilidad is not sold on Semilla: refused there, served from Profesional.
        assert c.get(CROP_PROFIT).status_code == 403
        Tenant.objects.filter(pk=farm["tenant"].pk).update(plan="profesional")
        data = c.get(CROP_PROFIT).data
        row = next(r for r in data["results"] if r["code"] == "C1")
        assert row["ingresos"] == 2_000_000.0
        assert row["costo_siembra"] == 500_000.0
        assert row["costo_mantenimiento"] == 200_000.0
        assert row["costo_insumos"] == 3_000.0
        assert row["costos_total"] == 703_000.0
        assert row["utilidad"] == 1_297_000.0
        assert row["margen_pct"] == 64.85
        assert row["batches"] == 1
        empty = next(r for r in data["results"] if r["code"] == "C0")
        assert empty["ingresos"] == 0.0
        assert empty["margen_pct"] is None
