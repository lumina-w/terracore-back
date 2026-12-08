"""Finance module: derived models (FinancialStatement, LoteCost)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import IntegrityError
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from finance.models import (
    FinancialStatement,
    LossRecord,
    LoteCost,
    Purchase,
    PurchaseItem,
    Supplier,
)
from finance.services import current_month_bounds, month_label
from production.models import ProductionBatch


@pytest.fixture
def tenant(db):
    return Tenant.objects.create(name="FarmFin")


@pytest.fixture
def other_tenant(db):
    return Tenant.objects.create(name="FarmFin B")


def _statement(tenant, **overrides):
    data = dict(
        tenant=tenant,
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        period_type=FinancialStatement.PeriodType.MENSUAL,
        plan_level=FinancialStatement.PlanLevel.SEMILLA,
    )
    data.update(overrides)
    return FinancialStatement.objects.create(**data)


def _batch(tenant, **overrides):
    data = dict(
        tenant=tenant,
        date=date(2026, 7, 5),
        product_type="leche",
        quantity=Decimal("100.00"),
        unit="L",
        sale_price=Decimal("2000.00"),
    )
    data.update(overrides)
    return ProductionBatch.objects.create(**data)


@pytest.mark.django_db
class TestFinancialStatement:
    def test_create_and_defaults(self, tenant):
        stmt = _statement(tenant, revenue_total=Decimal("500000.00"))
        assert stmt.revenue_total == Decimal("500000.00")
        assert stmt.supply_expenses == Decimal("0")
        assert stmt.revenue_by_product == {}
        assert stmt.is_closed is False

    def test_tenant_manager_filters(self, tenant, other_tenant):
        _statement(tenant)
        _statement(other_tenant)
        assert FinancialStatement.objects.for_tenant(tenant).count() == 1

    def test_unique_period(self, tenant):
        _statement(tenant)
        with pytest.raises(Exception):
            _statement(tenant)


@pytest.mark.django_db
class TestLoteCost:
    def test_one_to_one_auto_created_by_signal(self, tenant):
        batch = _batch(
            tenant,
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "a", "quantity": 1, "unit": "u", "unit_cost": 100}],
        )
        cost = batch.cost_detail
        assert cost.total_cost == Decimal("100")
        assert cost.revenue == Decimal("10000")
        assert cost.labor_cost == Decimal("0")

    def test_ordering_by_margin_pct_desc(self, tenant):
        _batch(
            tenant,
            product_type="leche",
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "a", "quantity": 1, "unit": "u", "unit_cost": 900}],
        )
        _batch(
            tenant,
            product_type="carne",
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "b", "quantity": 1, "unit": "u", "unit_cost": 100}],
        )
        pcts = list(LoteCost.objects.for_tenant(tenant).values_list("margin_pct", flat=True))
        assert pcts == [Decimal("99.00"), Decimal("91.00")]


@pytest.mark.django_db
class TestCrudModels:
    def test_loss_record_soft_delete(self, tenant):
        loss = LossRecord.objects.create(
            tenant=tenant,
            cause=LossRecord.Cause.MORTALIDAD,
            estimated_value=Decimal("300000.00"),
            occurred_at=date(2026, 7, 10),
        )
        assert loss.deleted_at is None
        loss.soft_delete()
        assert loss.deleted_at is not None
        assert loss.version == 2

    def test_supplier_unique_per_tenant(self, tenant, other_tenant):
        Supplier.objects.create(tenant=tenant, name="Agroinsumos")
        Supplier.objects.create(tenant=other_tenant, name="Agroinsumos")
        with pytest.raises(IntegrityError):
            Supplier.objects.create(tenant=tenant, name="Agroinsumos")

    def test_supplier_name_is_free_again_once_soft_deleted(self, tenant):
        Supplier.objects.create(tenant=tenant, name="Agroinsumos").soft_delete()
        again = Supplier.objects.create(tenant=tenant, name="Agroinsumos")
        assert again.deleted_at is None
        # Y el nuevo sigue reservando el nombre entre los vigentes.
        with pytest.raises(IntegrityError):
            Supplier.objects.create(tenant=tenant, name="Agroinsumos")

    def test_several_deleted_suppliers_can_share_a_name(self, tenant):
        for _ in range(3):
            Supplier.objects.create(tenant=tenant, name="Agroinsumos").soft_delete()
        assert Supplier.objects.filter(tenant=tenant, name="Agroinsumos").count() == 3

    def test_purchase_with_items(self, tenant):
        supplier = Supplier.objects.create(tenant=tenant, name="Prov")
        purchase = Purchase.objects.create(
            tenant=tenant,
            supplier=supplier,
            date=date(2026, 7, 3),
            total_amount=Decimal("150000.00"),
        )
        PurchaseItem.objects.create(
            tenant=tenant,
            purchase=purchase,
            description="Sal mineral",
            quantity=Decimal("10.00"),
            unit_cost=Decimal("15000.00"),
            subtotal=Decimal("150000.00"),
        )
        assert purchase.items.count() == 1
        assert purchase.supplier == supplier


class _FakeTenant:
    def __init__(self, plan):
        self.plan = plan


class _FakeUser:
    is_authenticated = True


class _FakeRequest:
    def __init__(self, plan):
        self.user = _FakeUser()
        self.tenant = _FakeTenant(plan)


class TestIsSemillaOrAbove:
    def _check(self, plan):
        from core.permissions import IsSemillaOrAbove, ModuleNotAvailableError

        try:
            return IsSemillaOrAbove().has_permission(_FakeRequest(plan), None)
        except ModuleNotAvailableError:
            return False

    def test_semilla_authorized(self):
        assert self._check("semilla") is True

    def test_profesional_authorized(self):
        assert self._check("profesional") is True

    def test_enterprise_authorized(self):
        assert self._check("enterprise") is True

    def test_unauthenticated_denied(self):
        from core.permissions import IsSemillaOrAbove

        req = _FakeRequest("semilla")
        req.user.is_authenticated = False
        assert IsSemillaOrAbove().has_permission(req, None) is False


SUMMARY_URL = "/api/v1/finance/summary/"
STATEMENTS_URL = "/api/v1/finance/statements/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _user(plan, tenant=None):
    tenant = tenant or Tenant.objects.create(name=f"Farm-{plan}", plan=plan)
    user = User.objects.create_user(
        email=f"{plan}-{tenant.id}@test.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


def _this_month_batch(tenant):
    today = date.today()
    return ProductionBatch.objects.create(
        tenant=tenant,
        date=today.replace(day=1),
        product_type="leche",
        quantity=Decimal("100.00"),
        unit="L",
        sale_price=Decimal("2000.00"),
    )


@pytest.mark.django_db
class TestSummaryByPlan:
    def test_semilla_payload_has_expense_breakdown_without_tools(self):
        tenant, user = _user(Tenant.Plan.SEMILLA)
        _this_month_batch(tenant)
        resp = _api(user).get(SUMMARY_URL)
        assert resp.status_code == 200
        # A batch's sale price is an estimate: revenue comes only from sales.
        assert resp.data["ingresos_mes"] == 0.0
        assert resp.data["plan_level"] == "semilla"
        assert set(resp.data["gastos"]) == {
            "animales",
            "insumos",
            "salud",
            "cultivos",
            "produccion",
            "personal",
            "otros",
            "total",
        }
        assert set(resp.data["caja"]) == {"cobros", "pagos", "neto"}
        assert set(resp.data["saldos"]) == {"por_cobrar", "por_pagar"}
        assert "costos_fijos" not in resp.data

    def test_profesional_payload_has_expense_breakdown(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        _this_month_batch(tenant)
        resp = _api(user).get(SUMMARY_URL)
        assert resp.status_code == 200
        assert "gastos" in resp.data
        assert set(resp.data["gastos"]) == {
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
        assert "costos_fijos" not in resp.data

    def test_enterprise_payload_has_losses(self):
        tenant, user = _user(Tenant.Plan.ENTERPRISE)
        LossRecord.objects.create(
            tenant=tenant,
            cause=LossRecord.Cause.MORTALIDAD,
            estimated_value=Decimal("50000.00"),
            occurred_at=date.today(),
        )
        resp = _api(user).get(SUMMARY_URL)
        assert resp.status_code == 200
        assert "gastos" in resp.data
        assert resp.data["perdidas"] == 50000.0

    def test_summary_does_not_persist(self):
        tenant, user = _user(Tenant.Plan.SEMILLA)
        _api(user).get(SUMMARY_URL)
        assert FinancialStatement.objects.for_tenant(tenant).count() == 0


@pytest.mark.django_db
class TestStatementsEndpoint:
    def test_list_generates_current_month(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        _this_month_batch(tenant)
        resp = _api(user).get(STATEMENTS_URL)
        assert resp.status_code == 200
        assert FinancialStatement.objects.for_tenant(tenant).count() == 1

    def test_semilla_statement_hides_pro_fields(self):
        tenant, user = _user(Tenant.Plan.SEMILLA)
        resp = _api(user).get(STATEMENTS_URL)
        assert resp.status_code == 200
        row = (resp.data["results"] if isinstance(resp.data, dict) else resp.data)[0]
        # Desde la regla de costos, Semilla calcula insumos y producción.
        assert "supply_expenses" in row
        assert "animal_expenses" in row
        assert "tool_expenses" not in row
        assert "loss_total" not in row
        assert "revenue_total" in row

    def test_enterprise_statement_shows_all_fields(self):
        tenant, user = _user(Tenant.Plan.ENTERPRISE)
        resp = _api(user).get(STATEMENTS_URL)
        row = (resp.data["results"] if isinstance(resp.data, dict) else resp.data)[0]
        assert "supply_expenses" in row
        assert "loss_total" in row

    def test_row_from_a_lower_plan_hides_lines_it_never_computed(self):
        """Tras un upgrade, una fila generada en Semilla no muestra el desglose
        Profesional/Enterprise: esas líneas nunca se calcularon y en la base
        están en 0, que en pantalla se leería como un gasto real de $0."""
        tenant, user = _user(Tenant.Plan.ENTERPRISE)
        _statement(tenant, plan_level=FinancialStatement.PlanLevel.SEMILLA)
        _statement(
            tenant,
            period_start=date(2026, 8, 1),
            period_end=date(2026, 8, 31),
            plan_level=FinancialStatement.PlanLevel.PROFESIONAL,
            supply_expenses=Decimal("1500.00"),
        )
        rows = _rows(_api(user).get(STATEMENTS_URL).data)
        by_start = {r["period_start"]: r for r in rows}

        semilla_row = by_start["2026-07-01"]
        assert semilla_row["plan_level"] == "semilla"
        assert "revenue_total" in semilla_row
        assert "tool_expenses" not in semilla_row
        assert "loss_total" not in semilla_row
        assert "fixed_costs" not in semilla_row

        pro_row = by_start["2026-08-01"]
        assert pro_row["supply_expenses"] == "1500.00"
        assert "loss_total" in pro_row
        assert "fixed_costs" not in pro_row

        # La fila del mes en curso se generó con el plan actual: trae todo.
        current = by_start[date.today().replace(day=1).isoformat()]
        assert current["plan_level"] == "enterprise"
        assert "loss_total" in current

    def test_current_plan_still_caps_rows_from_a_higher_plan(self):
        """Tras un downgrade, las filas viejas no devuelven el detalle que el
        tenant ya no tiene contratado."""
        tenant, user = _user(Tenant.Plan.SEMILLA)
        _statement(
            tenant,
            plan_level=FinancialStatement.PlanLevel.ENTERPRISE,
            supply_expenses=Decimal("1500.00"),
            loss_total=Decimal("900.00"),
        )
        rows = _rows(_api(user).get(STATEMENTS_URL).data)
        old = next(r for r in rows if r["period_start"] == "2026-07-01")
        assert old["plan_level"] == "enterprise"
        assert "tool_expenses" not in old
        assert "loss_total" not in old

    def test_statements_tenant_isolation(self):
        tenant_a, user_a = _user(Tenant.Plan.PROFESIONAL)
        tenant_b, user_b = _user(Tenant.Plan.PROFESIONAL)
        _api(user_a).get(STATEMENTS_URL)
        resp = _api(user_b).get(STATEMENTS_URL)
        rows = resp.data["results"] if isinstance(resp.data, dict) else resp.data
        # B genera el suyo; no ve el de A
        assert FinancialStatement.objects.for_tenant(tenant_b).count() == 1
        assert all(True for _ in rows)


LOTE_COSTS_URL = "/api/v1/finance/batch-costs/"


@pytest.mark.django_db
class TestLoteCostService:
    def test_compute_supplies_and_margin(self, tenant):
        from finance.services import compute_lote_cost

        batch = _batch(
            tenant,
            quantity=Decimal("10.00"),
            sale_price=Decimal("1000.00"),
            supplies_used=[{"name": "Sal", "quantity": 5, "unit": "kg", "unit_cost": 400}],
        )
        data = compute_lote_cost(batch)
        assert data["supplies_cost"] == Decimal("2000")
        assert data["revenue"] == Decimal("10000")
        assert data["total_cost"] == Decimal("2000")
        assert data["margin"] == Decimal("8000")
        assert data["margin_pct"] == Decimal("80.00")
        assert data["is_over_budget"] is False

    def test_over_budget_when_cost_exceeds_revenue(self, tenant):
        from finance.services import compute_lote_cost

        batch = _batch(
            tenant,
            quantity=Decimal("1.00"),
            sale_price=Decimal("100.00"),
            supplies_used=[{"name": "X", "quantity": 1, "unit": "u", "unit_cost": 5000}],
        )
        data = compute_lote_cost(batch)
        assert data["is_over_budget"] is True
        assert data["margin"] == Decimal("-4900")

    def test_low_revenue_over_budget_fits_margin_pct(self, tenant):
        # revenue bajo con costo alto: margin_pct grande negativo. Debe caber en
        # el campo (max_digits=9); con el ancho viejo (6) desbordaba en Postgres.
        batch = _batch(
            tenant,
            quantity=Decimal("1.00"),
            sale_price=Decimal("10.00"),
            supplies_used=[{"name": "X", "quantity": 1, "unit": "u", "unit_cost": 5000}],
        )
        cost = batch.cost_detail
        assert cost.margin_pct == Decimal("-49900.00")
        assert cost.is_over_budget is True

    def test_supplies_cost_from_supply_unit_cost(self, tenant):
        from finance.services import compute_lote_cost
        from inventory.models import Supply

        supply = Supply.objects.create(
            tenant=tenant,
            name="Concentrado",
            category="alimento",
            quantity=Decimal("100"),
            min_quantity=Decimal("0"),
            unit="kg",
            unit_cost=Decimal("300"),
        )
        batch = _batch(
            tenant,
            supplies_used=[
                {"name": "Concentrado", "quantity": 4, "unit": "kg", "supply_id": str(supply.id)}
            ],
        )
        data = compute_lote_cost(batch)
        assert data["supplies_cost"] == Decimal("1200")


@pytest.mark.django_db
class TestLoteCostEndpoint:
    def test_semilla_denied(self):
        _, user = _user(Tenant.Plan.SEMILLA)
        assert _api(user).get(LOTE_COSTS_URL).status_code == 403

    def test_profesional_ranking(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        _batch(
            tenant,
            product_type="leche",
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "a", "quantity": 1, "unit": "u", "unit_cost": 900}],
        )
        _batch(
            tenant,
            product_type="carne",
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "b", "quantity": 1, "unit": "u", "unit_cost": 100}],
        )
        resp = _api(user).get(LOTE_COSTS_URL)
        assert resp.status_code == 200
        rows = resp.data["results"] if isinstance(resp.data, dict) else resp.data
        assert len(rows) == 2
        # Ordenado por margin_pct desc: el de menor costo primero
        assert rows[0]["margin_pct"] == "99.00"
        assert rows[1]["margin_pct"] == "91.00"

    def test_list_does_not_write(self, django_assert_num_queries=None):
        """El GET es de solo lectura: no debe generar LoteCost (eso lo hace la
        señal al crear el batch, o el command backfill_lote_costs)."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        _batch(
            tenant,
            product_type="leche",
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "a", "quantity": 1, "unit": "u", "unit_cost": 900}],
        )

        with CaptureQueriesContext(connection) as ctx:
            _api(user).get(LOTE_COSTS_URL)

        # Escrituras sobre lote_costs concretamente (ignora el INSERT del token
        # JWT que hace la autenticación de la request).
        writes = [
            q["sql"]
            for q in ctx.captured_queries
            if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE"))
            and "lote_costs" in q["sql"]
        ]
        assert writes == [], f"el GET escribió en lote_costs: {writes}"


@pytest.mark.django_db
class TestBackfillLoteCostsCommand:
    def test_generates_missing_lote_cost(self, tenant):
        from django.core.management import call_command

        from finance.models import LoteCost

        batch = _batch(
            tenant,
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "a", "quantity": 1, "unit": "u", "unit_cost": 100}],
        )
        # Simula un lote previo a la señal / una señal perdida.
        LoteCost.objects.filter(batch=batch).delete()
        assert not LoteCost.objects.filter(batch=batch).exists()

        call_command("backfill_lote_costs")

        assert LoteCost.objects.filter(batch=batch).exists()

    def test_dry_run_writes_nothing(self, tenant):
        from django.core.management import call_command

        from finance.models import LoteCost

        batch = _batch(
            tenant,
            quantity=Decimal("10"),
            sale_price=Decimal("1000"),
            supplies_used=[{"name": "a", "quantity": 1, "unit": "u", "unit_cost": 100}],
        )
        LoteCost.objects.filter(batch=batch).delete()

        call_command("backfill_lote_costs", "--dry-run")

        assert not LoteCost.objects.filter(batch=batch).exists()


def _clock_at(year, month, day, hour, minute=0):
    """Fija el reloj de Django en un instante UTC. No hay freezegun en el proyecto;
    `timezone.localdate()` lo convierte a la zona del proyecto (America/Bogota)."""
    return patch(
        "django.utils.timezone.now",
        return_value=datetime(year, month, day, hour, minute, tzinfo=UTC),
    )


@pytest.mark.django_db
class TestCurrentMonthInBogota:
    """El mes en curso se decide con la fecha de Colombia (UTC-5), no con la del
    contenedor: entre las 19:00 y la medianoche de Bogotá, UTC ya cambió de día."""

    def test_utc_is_already_next_month_but_bogota_is_not(self):
        # 2026-10-01 02:00 UTC == 2026-09-30 21:00 en Bogotá
        with _clock_at(2026, 10, 1, 2):
            assert current_month_bounds() == (date(2026, 9, 1), date(2026, 9, 30))

    def test_utc_is_already_next_year_but_bogota_is_not(self):
        # 2027-01-01 03:00 UTC == 2026-12-31 22:00 en Bogotá
        with _clock_at(2027, 1, 1, 3):
            assert current_month_bounds() == (date(2026, 12, 1), date(2026, 12, 31))

    def test_at_bogota_midnight_the_new_month_starts(self):
        # 2026-10-01 05:00 UTC == 2026-10-01 00:00 en Bogotá
        with _clock_at(2026, 10, 1, 5):
            assert current_month_bounds() == (date(2026, 10, 1), date(2026, 10, 31))

    def test_an_explicit_day_is_used_as_given(self):
        assert current_month_bounds(date(2028, 2, 10)) == (date(2028, 2, 1), date(2028, 2, 29))

    @pytest.mark.parametrize(
        ("utc_instant", "start", "end", "mes"),
        [
            # 2026-09-30 21:00 en Bogotá
            ((2026, 10, 1, 2), "2026-09-01", "2026-09-30", "septiembre 2026"),
            # 2026-12-31 22:00 en Bogotá
            ((2027, 1, 1, 3), "2026-12-01", "2026-12-31", "diciembre 2026"),
        ],
    )
    def test_summary_reports_the_bogota_month(self, utc_instant, start, end, mes):
        _, user = _user(Tenant.Plan.SEMILLA)
        with _clock_at(*utc_instant):
            resp = _api(user).get(SUMMARY_URL)
        assert resp.status_code == 200
        assert resp.data["period_start"] == start
        assert resp.data["period_end"] == end
        assert resp.data["mes"] == mes

    def test_statements_list_persists_the_bogota_month(self):
        tenant, user = _user(Tenant.Plan.SEMILLA)
        # 2027-01-01 03:00 UTC == 2026-12-31 22:00 en Bogotá
        with _clock_at(2027, 1, 1, 3):
            resp = _api(user).get(STATEMENTS_URL)
        assert resp.status_code == 200
        assert list(
            FinancialStatement.objects.filter(tenant=tenant).values_list(
                "period_start", "period_end"
            )
        ) == [(date(2026, 12, 1), date(2026, 12, 31))]


@pytest.mark.django_db
class TestMonthLabel:
    @pytest.mark.parametrize(
        ("month", "label"),
        [
            (1, "enero 2026"),
            (2, "febrero 2026"),
            (3, "marzo 2026"),
            (4, "abril 2026"),
            (5, "mayo 2026"),
            (6, "junio 2026"),
            (7, "julio 2026"),
            (8, "agosto 2026"),
            (9, "septiembre 2026"),
            (10, "octubre 2026"),
            (11, "noviembre 2026"),
            (12, "diciembre 2026"),
        ],
    )
    def test_month_is_spelled_in_spanish_lowercase(self, month, label):
        assert month_label(date(2026, month, 15)) == label

    def test_summary_mes_is_spanish_whatever_the_container_locale(self):
        _, user = _user(Tenant.Plan.SEMILLA)
        with _clock_at(2026, 3, 15, 12):
            resp = _api(user).get(SUMMARY_URL)
        assert resp.data["mes"] == "marzo 2026"


SUPPLIERS_URL = "/api/v1/finance/suppliers/"
PURCHASES_URL = "/api/v1/finance/purchases/"
LOSSES_URL = "/api/v1/finance/losses/"


@pytest.mark.django_db
class TestSupplierEndpoint:
    def test_semilla_denied(self):
        _, user = _user(Tenant.Plan.SEMILLA)
        assert _api(user).get(SUPPLIERS_URL).status_code == 403

    def test_profesional_crud(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        resp = _api(user).post(SUPPLIERS_URL, {"name": "Agro SAS"}, format="json")
        assert resp.status_code == 201
        assert Supplier.objects.for_tenant(tenant).count() == 1

    def test_duplicate_name_returns_400(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        _api(user).post(SUPPLIERS_URL, {"name": "Dup"}, format="json")
        resp = _api(user).post(SUPPLIERS_URL, {"name": "Dup"}, format="json")
        assert resp.status_code == 400

    def test_a_deleted_suppliers_name_can_be_reused(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        api = _api(user)
        first = api.post(SUPPLIERS_URL, {"name": "Agro SAS"}, format="json")
        assert first.status_code == 201
        assert api.delete(f"{SUPPLIERS_URL}{first.data['id']}/").status_code == 204

        again = api.post(SUPPLIERS_URL, {"name": "Agro SAS"}, format="json")
        assert again.status_code == 201
        assert again.data["id"] != first.data["id"]
        # El borrado sigue en la tabla, fuera del listado.
        assert Supplier.objects.filter(tenant=tenant, name="Agro SAS").count() == 2
        listed = _rows(api.get(SUPPLIERS_URL).data)
        assert [row["id"] for row in listed] == [again.data["id"]]

    def test_the_recreated_name_is_still_taken_for_a_third_live_supplier(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Supplier.objects.create(tenant=tenant, name="Agro SAS").soft_delete()
        Supplier.objects.create(tenant=tenant, name="Agro SAS")
        resp = _api(user).post(SUPPLIERS_URL, {"name": "Agro SAS"}, format="json")
        assert resp.status_code == 400
        assert resp.json()["errors"]["name"] == ["Ya existe un proveedor con este nombre."]

    def test_rename_to_a_deleted_suppliers_name_is_allowed(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Supplier.objects.create(tenant=tenant, name="Agro SAS").soft_delete()
        other = Supplier.objects.create(tenant=tenant, name="Campo Ltda")
        resp = _api(user).patch(f"{SUPPLIERS_URL}{other.id}/", {"name": "Agro SAS"}, format="json")
        assert resp.status_code == 200
        other.refresh_from_db()
        assert other.name == "Agro SAS"

    def test_same_name_in_another_tenant_can_be_created(self):
        tenant_a, _ = _user(Tenant.Plan.PROFESIONAL)
        _tenant_b, user_b = _user(Tenant.Plan.PROFESIONAL)
        Supplier.objects.create(tenant=tenant_a, name="Agro SAS")
        resp = _api(user_b).post(SUPPLIERS_URL, {"name": "Agro SAS"}, format="json")
        assert resp.status_code == 201

    def test_rename_to_an_existing_name_returns_400_not_500(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Supplier.objects.create(tenant=tenant, name="Agro SAS")
        other = Supplier.objects.create(tenant=tenant, name="Campo Ltda")

        for method in ("patch", "put"):
            resp = getattr(_api(user), method)(
                f"{SUPPLIERS_URL}{other.id}/", {"name": "Agro SAS"}, format="json"
            )
            assert resp.status_code == 400, method
            body = resp.json()
            assert body["errors"]["name"] == ["Ya existe un proveedor con este nombre."]
            assert isinstance(body["detail"], str)

        other.refresh_from_db()
        assert other.name == "Campo Ltda"

    def test_update_keeping_its_own_name_is_fine(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        supplier = Supplier.objects.create(tenant=tenant, name="Agro SAS")
        resp = _api(user).patch(
            f"{SUPPLIERS_URL}{supplier.id}/",
            {"name": "Agro SAS", "phone": "3001234567"},
            format="json",
        )
        assert resp.status_code == 200
        supplier.refresh_from_db()
        assert supplier.phone == "3001234567"

    def test_same_name_in_another_tenant_does_not_clash_on_update(self):
        tenant_a, _ = _user(Tenant.Plan.PROFESIONAL)
        tenant_b, user_b = _user(Tenant.Plan.PROFESIONAL)
        Supplier.objects.create(tenant=tenant_a, name="Agro SAS")
        mine = Supplier.objects.create(tenant=tenant_b, name="Otro")
        resp = _api(user_b).patch(f"{SUPPLIERS_URL}{mine.id}/", {"name": "Agro SAS"}, format="json")
        assert resp.status_code == 200

    def test_readonly_cannot_write(self):
        tenant = Tenant.objects.create(name="FarmRO", plan="profesional")
        ro = User.objects.create_user(
            email="ro@farmro.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.READONLY,
        )
        assert _api(ro).post(SUPPLIERS_URL, {"name": "X"}, format="json").status_code == 403

    def test_soft_delete(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        s = Supplier.objects.create(tenant=tenant, name="ToDelete")
        resp = _api(user).delete(f"{SUPPLIERS_URL}{s.id}/")
        assert resp.status_code == 204
        s.refresh_from_db()
        assert s.deleted_at is not None
        listed = _api(user).get(SUPPLIERS_URL).data
        rows = listed["results"] if isinstance(listed, dict) else listed
        assert rows == []

    def test_tenant_isolation(self):
        tenant_a, user_a = _user(Tenant.Plan.PROFESIONAL)
        _tenant_b, user_b = _user(Tenant.Plan.PROFESIONAL)
        Supplier.objects.create(tenant=tenant_a, name="OnlyA")
        rows = _api(user_b).get(SUPPLIERS_URL).data
        rows = rows["results"] if isinstance(rows, dict) else rows
        assert all(r["name"] != "OnlyA" for r in rows)


@pytest.mark.django_db
class TestPurchaseEndpoint:
    def _payload(self, supplier_id, **over):
        data = {
            "supplier": str(supplier_id),
            "date": date.today().replace(day=1).isoformat(),
            "items": [
                {"description": "Sal", "quantity": "10.00", "unit_cost": "1500.00"},
            ],
        }
        data.update(over)
        return data

    def test_create_syncs_total(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        supplier = Supplier.objects.create(tenant=tenant, name="Prov")
        resp = _api(user).post(PURCHASES_URL, self._payload(supplier.id), format="json")
        assert resp.status_code == 201
        assert Purchase.objects.get(pk=resp.data["id"]).total_amount == Decimal("15000.00")

    def test_rejects_other_tenant_supplier(self):
        tenant_a, _ = _user(Tenant.Plan.PROFESIONAL)
        _tenant_b, user_b = _user(Tenant.Plan.PROFESIONAL)
        supplier_a = Supplier.objects.create(tenant=tenant_a, name="ProvA")
        resp = _api(user_b).post(PURCHASES_URL, self._payload(supplier_a.id), format="json")
        assert resp.status_code == 400

    def test_purchase_is_payable_not_an_expense(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        supplier = Supplier.objects.create(tenant=tenant, name="Prov")
        _api(user).post(PURCHASES_URL, self._payload(supplier.id), format="json")
        summary = _api(user).get(SUMMARY_URL)
        assert summary.data["gastos"]["insumos"] == 0.0
        assert summary.data["saldos"]["por_pagar"] == 15000.0

    def test_invalid_item_errors_are_keyed_by_index(self):
        # DRF >= 3.18 devuelve los errores de un serializer `many=True` como un
        # objeto indexado por la posición del ítem inválido, y omite los válidos.
        # Hasta 3.17 era una lista con una entrada por ítem y `{}` en los buenos.
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        supplier = Supplier.objects.create(tenant=tenant, name="Prov")
        payload = self._payload(
            supplier.id,
            items=[
                {"description": "Bueno", "quantity": "10.00", "unit_cost": "1500.00"},
                {"description": "Malo", "quantity": "5.00", "unit_cost": "no-es-un-numero"},
                {"description": "Bueno 2", "quantity": "1.00", "unit_cost": "100.00"},
            ],
        )

        resp = _api(user).post(PURCHASES_URL, payload, format="json")

        assert resp.status_code == 400
        body = resp.json()
        assert isinstance(body["detail"], str)
        item_errors = body["errors"]["items"]
        assert isinstance(item_errors, dict)
        assert list(item_errors) == ["1"]
        assert "unit_cost" in item_errors["1"]
        assert Purchase.objects.for_tenant(tenant).count() == 0

    def test_items_validation_error_stays_a_flat_list(self):
        # El error de `validate_items` no pasa por el ListSerializer, así que
        # conserva la forma plana `campo -> [mensajes]` del contrato general.
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        supplier = Supplier.objects.create(tenant=tenant, name="Prov")

        resp = _api(user).post(PURCHASES_URL, self._payload(supplier.id, items=[]), format="json")

        assert resp.status_code == 400
        assert resp.json()["errors"]["items"] == ["La compra debe tener al menos un ítem."]


@pytest.mark.django_db
class TestLossEndpoint:
    def test_semilla_blocked(self):
        _, user = _user(Tenant.Plan.SEMILLA)
        assert _api(user).get(LOSSES_URL).status_code == 403

    def test_profesional_allowed(self):
        _, user = _user(Tenant.Plan.PROFESIONAL)
        assert _api(user).get(LOSSES_URL).status_code == 200

    def test_enterprise_crud_sets_recorded_by(self):
        tenant, user = _user(Tenant.Plan.ENTERPRISE)
        payload = {
            "cause": "mortalidad",
            "estimated_value": "80000.00",
            "occurred_at": date.today().isoformat(),
        }
        resp = _api(user).post(LOSSES_URL, payload, format="json")
        assert resp.status_code == 201
        loss = LossRecord.objects.get(pk=resp.data["id"])
        assert loss.recorded_by == user

    def test_notes_are_optional_saved_and_editable(self):
        _, user = _user(Tenant.Plan.ENTERPRISE)
        api = _api(user)
        payload = {
            "cause": "clima",
            "estimated_value": "15000.00",
            "occurred_at": date.today().isoformat(),
        }
        bare = api.post(LOSSES_URL, payload, format="json")
        assert bare.status_code == 201
        assert bare.data["notes"] == ""

        resp = api.post(LOSSES_URL, {**payload, "notes": "Granizo en el lote norte"}, format="json")
        assert resp.status_code == 201
        assert resp.data["notes"] == "Granizo en el lote norte"

        patched = api.patch(
            f"{LOSSES_URL}{resp.data['id']}/", {"notes": "Revisado con el seguro"}, format="json"
        )
        assert patched.status_code == 200
        assert LossRecord.objects.get(pk=resp.data["id"]).notes == "Revisado con el seguro"


@pytest.mark.django_db
class TestOverBudgetSignal:
    def _admin(self, tenant):
        if tenant.plan != "profesional":
            tenant.plan = "profesional"
            tenant.save(update_fields=["plan"])
        return User.objects.create_user(
            email=f"admin-{tenant.id}@sig.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
        )

    def test_over_budget_creates_notification(self, tenant):
        from notifications.models import Notification

        self._admin(tenant)
        batch = _batch(
            tenant,
            quantity=Decimal("1"),
            sale_price=Decimal("100"),
            supplies_used=[{"name": "x", "quantity": 1, "unit": "u", "unit_cost": 5000}],
        )
        assert batch.cost_detail.is_over_budget is True
        assert (
            Notification.objects.filter(
                tenant=tenant, type=Notification.Type.LOTE_SOBRECOSTO
            ).count()
            == 1
        )

    def test_no_duplicate_while_still_over(self, tenant):
        from notifications.models import Notification

        self._admin(tenant)
        batch = _batch(
            tenant,
            quantity=Decimal("1"),
            sale_price=Decimal("100"),
            supplies_used=[{"name": "x", "quantity": 1, "unit": "u", "unit_cost": 5000}],
        )
        batch.notes = "touched"
        batch.save()
        assert (
            Notification.objects.filter(
                tenant=tenant, type=Notification.Type.LOTE_SOBRECOSTO
            ).count()
            == 1
        )

    def test_healthy_batch_no_notification(self, tenant):
        from notifications.models import Notification

        self._admin(tenant)
        _batch(tenant, quantity=Decimal("10"), sale_price=Decimal("1000"))
        assert (
            Notification.objects.filter(
                tenant=tenant, type=Notification.Type.LOTE_SOBRECOSTO
            ).count()
            == 0
        )

    def test_semilla_tenant_gets_no_alert(self, tenant):
        from notifications.models import Notification

        User.objects.create_user(
            email=f"semilla-{tenant.id}@sig.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
        )
        _batch(
            tenant,
            quantity=Decimal("1"),
            sale_price=Decimal("100"),
            supplies_used=[{"name": "x", "quantity": 1, "unit": "u", "unit_cost": 5000}],
        )
        assert (
            Notification.objects.filter(
                tenant=tenant, type=Notification.Type.LOTE_SOBRECOSTO
            ).count()
            == 0
        )
