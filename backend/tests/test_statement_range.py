"""`GET /finance/statements/range/`: P&L de un rango, calculado al vuelo y sin persistir."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility, UserFacilityPermission
from finance.models import FinancialStatement, LossRecord, Purchase, Supplier
from finance.services import generate_statement, tenant_plan_level
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool
from production.models import ProductionBatch

URL = "/api/v1/finance/statements/range/"
TODAY = timezone.localdate()
FLOW_FIELDS = (
    "revenue_total",
    "animal_sales",
    "animal_expenses",
    "crop_expenses",
    "health_expenses",
    "supply_expenses",
    "production_costs",
    "tool_expenses",
    "loss_total",
    "expenses_total",
    "net_profit",
)


def _client(user):
    c = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(user)
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return c


def _seed(plan):
    tenant = Tenant.objects.create(name=f"Rango {plan}", plan=plan)
    fac = Facility.objects.create(tenant=tenant, name="Sede")
    admin = User.objects.create_user(
        email=f"a@{plan}.rango.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    supplier = Supplier.objects.create(tenant=tenant, name="P")
    supply = Supply.objects.create(
        tenant=tenant, facility=fac, name="Sal", category="otro", unit="kg", unit_cost=100
    )
    for i in range(0, 190, 7):
        day = TODAY - timedelta(days=i)
        animal = Animal.objects.create(
            tenant=tenant,
            facility=fac,
            code=f"A{i}",
            name="a",
            type="bovino",
            breed="x",
            birth_date=TODAY - timedelta(days=900),
            weight_kg=1,
            location="x",
            purchase_price=1000 + i,
            acquired_at=day,
        )
        if i % 14 == 0:
            Animal.objects.filter(pk=animal.pk).update(
                exit_reason="venta", sale_value=500 + i, exited_at=day
            )
        Crop.objects.create(
            tenant=tenant,
            facility=fac,
            code=f"C{i}",
            type="cereales",
            area_hectares=1,
            planting_date=day,
            planting_cost=100 + i,
            maintenance_cost=10,
        )
        ProductionBatch.objects.create(
            tenant=tenant,
            facility=fac,
            date=day,
            product_type="leche",
            quantity=Decimal("2.5"),
            unit="L",
            sale_price=100,
            cost=30 + i,
        )
        VaccineRecord.objects.create(
            tenant=tenant,
            animal=animal,
            vaccine_name="v",
            applied_at=timezone.now() - timedelta(days=i),
            expires_at=day,
            treatment_cost=20 + i,
        )
        move = StockMovement.objects.create(
            tenant=tenant,
            supply=supply,
            tipo="entrada",
            cantidad=Decimal("1.5"),
            cantidad_anterior=0,
            cantidad_nueva=1,
            unit_cost=100,
        )
        StockMovement.objects.filter(pk=move.pk).update(
            created_at=timezone.now() - timedelta(days=i)
        )
        Purchase.objects.create(
            tenant=tenant, supplier=supplier, facility=fac, date=day, total_amount=70 + i
        )
        Tool.objects.create(
            tenant=tenant, facility=fac, name=f"T{i}", last_maintenance=day, maintenance_cost=5 + i
        )
        LossRecord.objects.create(
            tenant=tenant, facility=fac, cause="otro", estimated_value=9 + i, occurred_at=day
        )
    return tenant, admin


def _sum_in_chunks(tenant, start, end, chunk):
    level = tenant_plan_level(tenant)
    totals = {f: Decimal("0") for f in FLOW_FIELDS}
    cursor = start
    while cursor <= end:
        stop = min(cursor + timedelta(days=chunk - 1), end)
        stmt = generate_statement(tenant, cursor, stop, level, persist=False)
        for f in FLOW_FIELDS:
            totals[f] += getattr(stmt, f)
        cursor = stop + timedelta(days=1)
    return totals


@pytest.mark.django_db
@pytest.mark.parametrize("plan", ["semilla", "profesional", "enterprise"])
@pytest.mark.parametrize(("days", "chunk"), [(7, 1), (91, 13), (183, 30)])
def test_range_equals_the_sum_of_its_parts(plan, days, chunk):
    tenant, admin = _seed(plan)
    start = TODAY - timedelta(days=days - 1)
    resp = _client(admin).get(URL, {"start": start.isoformat(), "end": TODAY.isoformat()})
    assert resp.status_code == 200, resp.data
    expected = _sum_in_chunks(tenant, start, TODAY, chunk)
    for field in FLOW_FIELDS:
        if field in resp.data:
            assert Decimal(str(resp.data[field])) == expected[field], field
    assert Decimal(resp.data["expenses_total"]) > 0
    assert resp.data["period_start"] == start.isoformat()
    assert resp.data["period_end"] == TODAY.isoformat()
    assert resp.data["plan_level"] == plan
    assert resp.data["equity_as_of"] == "today"
    assert "hoy" in resp.data["equity_note"]
    assert resp.data["calculo"]["gastos.total"]["formula"]
    assert FinancialStatement.objects.count() == 0


@pytest.mark.django_db
def test_plan_dependent_fields_match_the_statement_list():
    out = {}
    for plan in ("semilla", "profesional", "enterprise"):
        _, admin = _seed(plan)
        resp = _client(admin).get(
            URL, {"start": (TODAY - timedelta(days=30)).isoformat(), "end": TODAY.isoformat()}
        )
        out[plan] = set(resp.data)
    assert {"animal_expenses", "crop_expenses", "animal_sales", "supply_expenses"} <= out["semilla"]
    assert "tool_expenses" not in out["semilla"] and "loss_total" not in out["semilla"]
    assert {"tool_expenses", "loss_total"} <= out["profesional"]
    assert "fixed_costs" not in out["profesional"]
    assert {"tool_expenses", "loss_total", "fixed_costs"} <= out["enterprise"]
    assert out["semilla"] < out["profesional"] < out["enterprise"]


@pytest.mark.django_db
class TestValidation:
    @pytest.fixture(autouse=True)
    def _admin(self, db):
        self.tenant, self.admin = _seed("semilla")

    def _get(self, **params):
        return _client(self.admin).get(URL, params)

    def test_both_dates_are_required(self):
        resp = self._get(start=TODAY.isoformat())
        assert resp.status_code == 400
        assert resp.data["errors"]["end"] == ["Este campo es obligatorio (formato YYYY-MM-DD)."]
        resp = self._get(end=TODAY.isoformat())
        assert "start" in resp.data["errors"]

    def test_invalid_dates(self):
        resp = self._get(start="10/10/2026", end=TODAY.isoformat())
        assert resp.data["errors"]["start"] == ["Fecha inválida. Usa el formato YYYY-MM-DD."]

    def test_end_before_start(self):
        resp = self._get(start=TODAY.isoformat(), end=(TODAY - timedelta(days=1)).isoformat())
        assert resp.data["errors"]["end"] == ["La fecha final no puede ser anterior a la inicial."]

    def test_end_in_the_future(self):
        resp = self._get(start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())
        assert resp.data["errors"]["end"] == ["La fecha final no puede ser futura."]

    def test_span_limit(self):
        ok = self._get(start=(TODAY - timedelta(days=365)).isoformat(), end=TODAY.isoformat())
        assert ok.status_code == 200
        resp = self._get(start=(TODAY - timedelta(days=366)).isoformat(), end=TODAY.isoformat())
        assert resp.status_code == 400
        assert resp.data["errors"]["end"] == ["El rango no puede pasar de 366 días."]

    def test_facility_param_is_accepted(self):
        """El rango también existe por sede (detalle en `test_statement_facility_history`)."""
        fac = Facility.objects.filter(tenant=self.tenant).first()
        resp = _client(self.admin).get(
            URL, {"start": TODAY.isoformat(), "end": TODAY.isoformat(), "facility": str(fac.id)}
        )
        assert resp.status_code == 200
        assert resp.data["facility"] == fac.id
        assert FinancialStatement.objects.count() == 0

    def test_user_restricted_to_facilities_is_denied(self):
        fac = Facility.objects.filter(tenant=self.tenant).first()
        op = User.objects.create_user(
            email="op@rango.com", password="pass1234", tenant=self.tenant, role=User.Role.OPERATOR
        )
        UserFacilityPermission.objects.create(tenant=self.tenant, user=op, facility=fac)
        resp = _client(op).get(URL, {"start": TODAY.isoformat(), "end": TODAY.isoformat()})
        assert resp.status_code == 403

    def test_anonymous_is_refused(self):
        assert APIClient().get(URL).status_code in (401, 403)
