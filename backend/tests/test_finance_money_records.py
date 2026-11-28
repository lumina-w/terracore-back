"""Semilla money records: sales and collections, expenses and payments, the
purchase linked to its stock entry, batch cost and cost of sales, and the three
summary figures (result, cash, balances) with the records behind each one."""

from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility
from finance.models import LoteCost, Payment, PurchaseItem, Supplier
from finance.services import current_month_bounds
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply
from production.models import ProductionBatch

BASE = "/api/v1/finance"
TODAY = timezone.localdate()
FIRST, _END = current_month_bounds(TODAY)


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


def _supply(tenant, facility, quantity="0", unit_cost="1000"):
    return Supply.objects.create(
        tenant=tenant,
        facility=facility,
        code="I-1",
        name="Concentrado",
        category="alimento",
        quantity=Decimal(quantity),
        min_quantity=Decimal("0"),
        unit="kg",
        unit_cost=Decimal(unit_cost),
    )


def _batch(tenant, facility, quantity="100", cost="50000", supplies_used=None):
    return ProductionBatch.objects.create(
        tenant=tenant,
        facility=facility,
        date=FIRST,
        batch_code="L-1",
        product_type="leche",
        quantity=Decimal(quantity),
        unit="L",
        cost=Decimal(cost),
        sale_price=Decimal("9999"),
        supplies_used=supplies_used or [],
    )


def _post(client, path, payload):
    resp = client.post(f"{BASE}/{path}/", payload, format="json")
    assert resp.status_code == 201, resp.data
    return resp.data


def _eligible_worker(tenant, facility, client, email="worker@farm.test", batch=None):
    account = User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    worker = _post(
        client,
        "workers",
        {
            "name": "Trabajador",
            "facility": str(facility.id),
            "user": str(account.pk),
            "pay_type": "jornal",
        },
    )
    batch = batch or _batch(tenant, facility)
    batch.responsible = account
    batch.hours_worked = Decimal("2")
    batch.save(update_fields=["responsible", "hours_worked"])
    return worker


@pytest.fixture
def farm(db):
    return _client()


@pytest.fixture
def pro_farm(db):
    # Purchases, suppliers and batch costs start at Profesional.
    return _client("profesional")


def test_revenue_comes_only_from_registered_sales(farm):
    tenant, facility, client = farm
    batch = _batch(tenant, facility)  # its sale_price is an estimate, never revenue
    summary = client.get(f"{BASE}/summary/").data
    assert summary["ingresos_mes"] == 0.0

    _post(
        client,
        "sales",
        {
            "date": TODAY.isoformat(),
            "facility": str(facility.id),
            "product": "Queso",
            "batch": str(batch.id),
            "quantity": "4",
            "unit_price": "25000",
        },
    )
    summary = client.get(f"{BASE}/summary/").data
    assert summary["ingresos_mes"] == 100000.0
    assert summary["ingresos_detalle"] == {"Queso": 100000.0}


def test_summary_worked_hours_combine_production_and_health(farm):
    tenant, facility, client = farm
    batch = _batch(tenant, facility)
    batch.hours_worked = Decimal("2")
    batch.save(update_fields=["hours_worked"])
    animal = Animal.objects.create(
        tenant=tenant,
        facility=facility,
        code="BOV-HOURS",
        name="Niebla",
        type=Animal.Type.BOVINO,
        breed="Holstein",
        sex=Animal.Sex.HEMBRA,
        birth_date=TODAY,
        weight_kg=Decimal("300"),
        location="Potrero",
        purchase_price=Decimal("0"),
    )
    VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        facility=facility,
        applied_at=timezone.now(),
        hours_worked=Decimal("3"),
    )

    summary = client.get(f"{BASE}/summary/").data
    assert summary["horas_trabajadas"] == 5.0


def test_sale_from_batch_uses_its_available_quantity_and_brings_cost_of_sales(farm):
    tenant, facility, client = farm
    supply = _supply(tenant, facility, quantity="10", unit_cost="2000")
    # Batch cost: 10 kg x 2000 (supplies) + 50000 (extra) + 30000 (linked wage) = 100000
    batch = _batch(
        tenant,
        facility,
        supplies_used=[{"supply_id": str(supply.pk), "quantity": "10"}],
    )
    worker = _eligible_worker(tenant, facility, client, "ordeño@farm.test", batch)
    _post(
        client,
        "expenses",
        {
            "category": "jornal",
            "description": "Jornal de ordeño",
            "date": TODAY.isoformat(),
            "facility": str(facility.id),
            "amount": "30000",
            "worker": worker["id"],
            "batch": str(batch.pk),
        },
    )
    cost = LoteCost.objects.get(batch=batch)
    assert cost.labor_cost == Decimal("30000")
    assert cost.total_cost == Decimal("100000")

    sale = {
        "date": TODAY.isoformat(),
        "facility": str(facility.id),
        "batch": str(batch.pk),
        "product": "Leche",
        "quantity": "40",
        "unit_price": "3000",
    }
    _post(client, "sales", sale)
    too_much = client.post(f"{BASE}/sales/", {**sale, "quantity": "61"}, format="json")
    assert too_much.status_code == 400
    assert "60" in str(too_much.data)

    summary = client.get(f"{BASE}/summary/").data
    assert summary["ingresos_mes"] == 120000.0
    # 40 of 100 units at 1000 each; the batch-linked wage is in the cost, not in
    # personnel expenses, and the extra cost is not a period expense.
    assert summary["gastos"]["produccion"] == 40000.0
    assert summary["gastos"]["personal"] == 0.0
    assert summary["utilidad_estimada"] == 80000.0
    cost.refresh_from_db()
    assert cost.revenue == Decimal("120000")


def test_partial_collection_and_payment_drive_cash_and_balances(farm):
    tenant, facility, client = farm
    batch = _batch(tenant, facility)
    sale = _post(
        client,
        "sales",
        {
            "date": TODAY.isoformat(),
            "facility": str(facility.id),
            "product": "Queso",
            "batch": str(batch.id),
            "quantity": "10",
            "unit_price": "10000",
        },
    )
    worker = _eligible_worker(tenant, facility, client, "mayordomo@farm.test", batch=batch)
    expense = _post(
        client,
        "expenses",
        {
            "category": "salario",
            "description": "Salario mayordomo",
            "date": TODAY.isoformat(),
            "period_start": FIRST.isoformat(),
            "period_end": TODAY.isoformat(),
            "facility": str(facility.id),
            "amount": "80000",
            "worker": worker["id"],
        },
    )
    _post(client, "payments", {"sale": sale["id"], "date": TODAY.isoformat(), "amount": "30000"})
    _post(
        client,
        "payments",
        {"expense": expense["id"], "date": TODAY.isoformat(), "amount": "50000"},
    )
    over = client.post(
        f"{BASE}/payments/",
        {"sale": sale["id"], "date": TODAY.isoformat(), "amount": "70001"},
        format="json",
    )
    assert over.status_code == 400

    summary = client.get(f"{BASE}/summary/").data
    # 100000 sold - 80000 personnel - 5000 cost of sales (10 of 100 units of a 50000 batch).
    assert summary["gastos"]["produccion"] == 5000.0
    assert summary["utilidad_estimada"] == 15000.0
    assert summary["gastos"]["personal"] == 80000.0
    assert summary["caja"] == {"cobros": 30000.0, "pagos": 50000.0, "neto": -20000.0}
    assert summary["saldos"] == {"por_cobrar": 70000.0, "por_pagar": 30000.0}

    detail = client.get(f"{BASE}/summary/detail/", {"figure": "por_cobrar"}).data
    assert detail["total"] == 70000.0
    assert detail["results"][0]["model"] == "sale"
    assert detail["results"][0]["id"] == sale["id"]

    got = client.get(f"{BASE}/sales/{sale['id']}/").data
    assert got["paid_amount"] == "30000.00"
    assert got["outstanding"] == "70000.00"


def test_payment_takes_direction_and_facility_from_its_record(farm):
    tenant, facility, client = farm
    batch = _batch(tenant, facility)
    sale = _post(
        client,
        "sales",
        {
            "date": TODAY.isoformat(),
            "facility": str(facility.id),
            "product": "Queso",
            "batch": str(batch.id),
            "quantity": "1",
            "unit_price": "5000",
        },
    )
    payment = _post(
        client, "payments", {"sale": sale["id"], "date": TODAY.isoformat(), "amount": "5000"}
    )
    assert payment["direction"] == "cobro"
    assert str(payment["facility"]) == str(facility.id)
    both = client.post(
        f"{BASE}/payments/",
        {"sale": sale["id"], "expense": sale["id"], "date": TODAY.isoformat(), "amount": "1"},
        format="json",
    )
    assert both.status_code == 400


def test_received_purchase_leaves_linked_stock_entry_and_is_cash_when_paid(pro_farm):
    tenant, facility, client = pro_farm
    supply = _supply(tenant, facility, quantity="5", unit_cost="900")
    supplier = Supplier.objects.create(tenant=tenant, name="Agro")
    purchase = _post(
        client,
        "purchases",
        {
            "supplier": str(supplier.pk),
            "facility": str(facility.id),
            "date": TODAY.isoformat(),
            "invoice_number": "F-1",
            "status": "recibida",
            "items": [{"supply": str(supply.pk), "quantity": "20", "unit_cost": "1000"}],
        },
    )
    item = PurchaseItem.objects.get(purchase_id=purchase["id"])
    assert item.stock_movement is not None
    assert item.stock_movement.tipo == StockMovement.Tipo.ENTRADA
    supply.refresh_from_db()
    assert supply.quantity == Decimal("25")
    assert supply.unit_cost == Decimal("1000")

    summary = client.get(f"{BASE}/summary/").data
    # Buying is not an expense: it is owed until paid.
    assert summary["gastos"]["insumos"] == 0.0
    assert summary["saldos"]["por_pagar"] == 20000.0
    assert summary["caja"]["pagos"] == 0.0

    # Resending the same lines (offline push) is fine; changing them is not.
    same = client.patch(
        f"{BASE}/purchases/{purchase['id']}/",
        {
            "status": "pagada",
            "items": [{"supply": str(supply.pk), "quantity": "20", "unit_cost": "1000"}],
        },
        format="json",
    )
    assert same.status_code == 200, same.data
    assert Payment.objects.filter(purchase_id=purchase["id"]).count() == 1
    changed = client.patch(
        f"{BASE}/purchases/{purchase['id']}/",
        {"items": [{"supply": str(supply.pk), "quantity": "21", "unit_cost": "1000"}]},
        format="json",
    )
    assert changed.status_code == 400

    summary = client.get(f"{BASE}/summary/").data
    assert summary["saldos"]["por_pagar"] == 0.0
    assert summary["caja"]["pagos"] == 20000.0
    supply.refresh_from_db()
    assert supply.quantity == Decimal("25")


def test_general_consumption_is_an_expense_at_unit_cost(farm):
    tenant, facility, client = farm
    supply = _supply(tenant, facility, quantity="10", unit_cost="1500")
    StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        tipo=StockMovement.Tipo.SALIDA,
        cantidad=Decimal("4"),
        cantidad_anterior=Decimal("10"),
        cantidad_nueva=Decimal("6"),
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
    )
    StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        tipo=StockMovement.Tipo.SALIDA,
        cantidad=Decimal("2"),
        cantidad_anterior=Decimal("6"),
        cantidad_nueva=Decimal("4"),
        reason=StockMovement.StockReason.PRODUCCION_REGISTRADA,
    )
    summary = client.get(f"{BASE}/summary/").data
    assert summary["gastos"]["insumos"] == 6000.0


def test_workers_and_hours_are_recorded_without_cost(farm):
    tenant, facility, client = farm
    account = User.objects.create_user(
        email="pedro@farm.test", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    missing_user = client.post(
        f"{BASE}/workers/",
        {"name": "Sin cuenta", "facility": str(facility.id), "pay_type": "jornal"},
        format="json",
    )
    assert missing_user.status_code == 400
    assert "user" in missing_user.data["errors"]
    worker = _post(
        client,
        "workers",
        {
            "name": "Pedro",
            "facility": str(facility.id),
            "user": str(account.pk),
            "pay_type": "jornal",
        },
    )
    assert str(worker["user"]) == str(account.pk)
    no_hours = client.post(
        f"{BASE}/work-logs/",
        {
            "worker": worker["id"],
            "facility": str(facility.id),
            "date": TODAY.isoformat(),
            "hours": "2",
            "activity": "Apoyo en jornada de vacunación",
        },
        format="json",
    )
    assert no_hours.status_code == 400
    batch = _batch(tenant, facility)
    batch.responsible = account
    batch.hours_worked = Decimal("2")
    batch.save(update_fields=["responsible", "hours_worked"])
    log = _post(
        client,
        "work-logs",
        {
            "worker": worker["id"],
            "facility": str(facility.id),
            "date": TODAY.isoformat(),
            "hours": "2",
            "activity": "Apoyo en jornada de vacunación",
        },
    )
    assert log["worker_name"] == "Pedro"
    no_worker_expense = client.post(
        f"{BASE}/expenses/",
        {
            "category": "jornal",
            "description": "Jornal",
            "facility": str(facility.id),
            "date": TODAY.isoformat(),
            "amount": "20000",
        },
        format="json",
    )
    assert no_worker_expense.status_code == 400
    assert "worker" in no_worker_expense.data["errors"]
    summary = client.get(f"{BASE}/summary/").data
    assert summary["gastos"]["total"] == 0.0
    bad = client.post(
        f"{BASE}/work-logs/",
        {
            "worker": worker["id"],
            "facility": str(facility.id),
            "date": TODAY.isoformat(),
            "hours": "25",
            "activity": "x",
        },
        format="json",
    )
    assert bad.status_code == 400


def test_summary_accepts_a_period_and_detail_rejects_unknown_figures(farm):
    tenant, facility, client = farm
    resp = client.get(f"{BASE}/summary/", {"start": FIRST.isoformat(), "end": TODAY.isoformat()})
    assert resp.status_code == 200
    assert resp.data["period_start"] == FIRST.isoformat()
    assert client.get(f"{BASE}/summary/detail/", {"figure": "x"}).status_code == 400


def test_other_tenant_records_are_rejected(farm):
    tenant, facility, client = farm
    other, other_facility, _ = _client("profesional")
    batch = _batch(other, other_facility)
    resp = client.post(
        f"{BASE}/sales/",
        {
            "date": TODAY.isoformat(),
            "facility": str(facility.id),
            "batch": str(batch.pk),
            "product": "Leche",
            "quantity": "1",
            "unit_price": "1",
        },
        format="json",
    )
    assert resp.status_code == 400


def test_batch_cost_lists_its_unit_cost(pro_farm):
    tenant, facility, client = pro_farm
    batch = _batch(tenant, facility, quantity="40", cost="10000")
    rows = client.get(f"{BASE}/batch-costs/").data
    rows = rows["results"] if isinstance(rows, dict) else rows
    row = next(r for r in rows if r["batch"] == batch.pk)
    assert row["unit_cost"] == "250.00"


def test_animal_profitability_is_refused_on_semilla(farm):
    _, _, client = farm
    assert client.get(f"{BASE}/animal-profitability/").status_code == 403


def test_animal_profitability_is_available_and_scoped_by_facility(pro_farm):
    tenant, facility, client = pro_farm
    animal = Animal.objects.create(
        tenant=tenant,
        facility=facility,
        code="BOV-1",
        name="Luna",
        type=Animal.Type.BOVINO,
        breed="Holstein",
        sex=Animal.Sex.HEMBRA,
        birth_date=TODAY,
        weight_kg=Decimal("300"),
        location="Potrero",
        purchase_price=Decimal("100000"),
        acquired_at=TODAY,
        exit_reason=Animal.ExitReason.VENTA,
        sale_value=Decimal("160000"),
        exited_at=TODAY,
    )
    VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        facility=facility,
        vaccine_name="Vitaminas",
        applied_at=timezone.now(),
        dose_quantity=Decimal("2"),
        dose_unit_cost=Decimal("5000"),
        treatment_cost=Decimal("25000"),
    )
    response = client.get(f"{BASE}/animal-profitability/", {"facility": str(facility.id)})
    assert response.status_code == 200
    assert response.data["count"] == 1
    row = response.data["results"][0]
    assert str(row["animal"]) == str(animal.pk)
    assert row["costo_salud"] == 35000.0
    assert row["utilidad"] == 25000.0
