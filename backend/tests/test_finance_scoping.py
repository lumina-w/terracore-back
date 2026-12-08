"""P&L y panel: alcance por usuario en todos los bloques y registros borrados.

Dos agujeros del mismo tipo, en los que una cifra agregada incluía filas que no
debía:

- `finance/summary/` acotaba por `UserFacilityPermission` el bloque Semilla pero
  no los bloques Profesional y Enterprise: un usuario limitado a una sede veía
  el gasto en insumos, producción, herramientas y las pérdidas de toda la
  empresa, y con ellos una utilidad que no era la suya.
- El P&L (summary y statements) y el panel sumaban registros con borrado suave,
  que el resto de la app ya no muestra.
"""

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
from finance.models import Expense, FinancialStatement, LossRecord, Purchase, Sale, Supplier
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

SUMMARY_URL = "/api/v1/finance/summary/"
STATEMENTS_URL = "/api/v1/finance/statements/"
DASHBOARD_URL = "/api/v1/dashboard/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


def _first_of_month():
    return date.today().replace(day=1)


def _animal(tenant, code, facility=None, price="1000.00"):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal(price),
        facility=facility,
    )


def _operations(tenant, facility, tag, supplier):
    """Un registro de cada fuente del P&L en la sede, con montos por sede."""
    # Montos distintos por sede para que la suma equivocada no coincida por azar.
    k = Decimal("1") if tag == "A" else Decimal("10")
    batch = ProductionBatch.objects.create(
        tenant=tenant,
        batch_code=f"LT-{tag}",
        product_type="leche",
        quantity=Decimal("100.00"),
        unit="L",
        sale_price=Decimal("5.00") * k,
        cost=Decimal("40.00") * k,
        date=_first_of_month(),
        facility=facility,
    )
    # The whole batch sold at its price: revenue, and its cost as cost of sales.
    Sale.objects.create(
        tenant=tenant,
        facility=facility,
        date=_first_of_month(),
        batch=batch,
        product="leche",
        quantity=Decimal("100.00"),
        unit_price=Decimal("5.00") * k,
        total=Decimal("500.00") * k,
    )
    Expense.objects.create(
        tenant=tenant,
        facility=facility,
        category=Expense.Category.GENERAL,
        description=f"Gasto {tag}",
        date=_first_of_month(),
        amount=Decimal("30.00") * k,
    )
    Purchase.objects.create(
        tenant=tenant,
        supplier=supplier,
        facility=facility,
        date=_first_of_month(),
        invoice_number=f"F-{tag}",
        total_amount=Decimal("30.00") * k,
    )
    Tool.objects.create(
        tenant=tenant,
        code=f"HE-{tag}",
        name=f"Herramienta {tag}",
        last_maintenance=_first_of_month(),
        maintenance_cost=Decimal("20.00") * k,
        purchase_cost=Decimal("100.00") * k,
        facility=facility,
    )
    LossRecord.objects.create(
        tenant=tenant,
        cause=LossRecord.Cause.OTRO,
        estimated_value=Decimal("10.00") * k,
        occurred_at=_first_of_month(),
        facility=facility,
    )


@pytest.fixture
def world(db):
    """Tenant Enterprise con dos sedes y un usuario acotado a la A."""
    tenant = Tenant.objects.create(name="Finca P&L", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    boss = User.objects.create_user(
        email="boss@pl.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    scoped = User.objects.create_user(
        email="scoped@pl.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    supplier = Supplier.objects.create(tenant=tenant, name="Proveedor Único")
    _operations(tenant, a, "A", supplier)
    _operations(tenant, b, "B", supplier)
    return {"tenant": tenant, "a": a, "b": b, "boss": boss, "scoped": scoped}


@pytest.mark.django_db
class TestSummaryScopedUserSeesOnlyTheirFacilities:
    def test_profesional_block_is_scoped(self, world):
        resp = _api(world["scoped"]).get(SUMMARY_URL)
        assert resp.status_code == 200
        gastos = resp.data["gastos"]
        # Solo la sede A: el consolidado sería 30+300, 40+400 y 20+200.
        assert gastos["otros"] == 30.0
        assert gastos["produccion"] == 40.0
        assert gastos["herramientas"] == 20.0

    def test_enterprise_block_is_scoped(self, world):
        resp = _api(world["scoped"]).get(SUMMARY_URL)
        assert resp.status_code == 200
        assert resp.data["perdidas"] == 10.0

    def test_totals_and_profit_are_the_facility_ones(self, world):
        resp = _api(world["scoped"]).get(SUMMARY_URL)
        # Ingresos A = 100 x 5. Gastos A = 30 (otros) + 40 (costo de lo vendido) +
        # 20 + 10 (sin vacunas). La compra de 30 queda por pagar, no es gasto.
        assert resp.data["ingresos_mes"] == 500.0
        assert resp.data["gastos"]["total"] == 100.0
        assert resp.data["utilidad_estimada"] == 400.0

    def test_asking_for_a_forbidden_facility_returns_zeros_not_its_data(self, world):
        resp = _api(world["scoped"]).get(SUMMARY_URL, {"facility": str(world["b"].id)})
        assert resp.status_code == 200
        assert resp.data["gastos"]["total"] == 0.0
        assert resp.data["perdidas"] == 0.0

    def test_an_unrestricted_user_still_gets_the_consolidated_figures(self, world):
        resp = _api(world["boss"]).get(SUMMARY_URL)
        assert resp.data["gastos"]["otros"] == 330.0
        assert resp.data["gastos"]["produccion"] == 440.0
        assert resp.data["gastos"]["herramientas"] == 220.0
        assert resp.data["perdidas"] == 110.0


def _soft_delete_everything(tenant):
    for model in (
        Sale,
        Expense,
        ProductionBatch,
        Purchase,
        Tool,
        LossRecord,
        Supply,
        Animal,
        VaccineRecord,
    ):
        for row in model.objects.filter(tenant=tenant):
            row.soft_delete()


@pytest.fixture
def deleted_world(db):
    """Tenant Enterprise con una fila de cada fuente, todas borradas (suave)."""
    tenant = Tenant.objects.create(name="Finca Borrados", plan="enterprise")
    admin = User.objects.create_user(
        email="admin@borrados.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    supplier = Supplier.objects.create(tenant=tenant, name="Proveedor")
    _operations(tenant, None, "A", supplier)
    Supply.objects.create(
        tenant=tenant,
        code="IN-1",
        name="Insumo",
        category="alimento",
        quantity=Decimal("1.00"),
        min_quantity=Decimal("5.00"),
        unit="kg",
        unit_cost=Decimal("7.00"),
    )
    animal = _animal(tenant, "AN-1")
    today = timezone.localdate()
    VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name="Aftosa",
        applied_at=timezone.now(),
        expires_at=today - timedelta(days=1),
        treatment_cost=Decimal("15.00"),
    )
    VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name="Brucelosis",
        applied_at=timezone.now(),
        expires_at=today + timedelta(days=5),
        treatment_cost=Decimal("15.00"),
    )
    _soft_delete_everything(tenant)
    return tenant, admin


@pytest.mark.django_db
class TestSoftDeletedRowsDoNotCount:
    def test_summary_ignores_every_deleted_source(self, deleted_world):
        _, admin = deleted_world
        resp = _api(admin).get(SUMMARY_URL)
        assert resp.status_code == 200
        data = resp.data
        assert data["ingresos_mes"] == 0.0
        assert data["ingresos_detalle"] == {}
        assert data["gastos_salud_mes"] == 0.0
        assert data["gastos"] == {
            "animales": 0.0,
            "cultivos": 0.0,
            "salud": 0.0,
            "insumos": 0.0,
            "produccion": 0.0,
            "personal": 0.0,
            "otros": 0.0,
            "herramientas": 0.0,
            "total": 0.0,
        }
        assert data["saldos"] == {"por_cobrar": 0.0, "por_pagar": 0.0}
        assert data["perdidas"] == 0.0
        assert data["utilidad_estimada"] == 0.0
        assert data["valor_inventario"] == 0.0
        assert data["valor_herramientas"] == 0.0
        assert data["valor_hato"] == 0.0
        assert data["patrimonio_estimado"] == 0.0

    def test_statement_ignores_deleted_rows(self, deleted_world):
        tenant, admin = deleted_world
        resp = _api(admin).get(STATEMENTS_URL)
        assert resp.status_code == 200
        stmt = FinancialStatement.objects.for_tenant(tenant).get()
        assert stmt.revenue_total == Decimal("0")
        assert stmt.expenses_total == Decimal("0")
        assert stmt.loss_total == Decimal("0")
        assert stmt.estimated_equity == Decimal("0")

    def test_a_live_row_still_counts_next_to_a_deleted_one(self, deleted_world):
        tenant, admin = deleted_world
        batch = ProductionBatch.objects.create(
            tenant=tenant,
            date=_first_of_month(),
            batch_code="L-LIVE",
            product_type="leche",
            quantity=Decimal("10.00"),
            unit="L",
        )
        Sale.objects.create(
            tenant=tenant,
            batch=batch,
            date=_first_of_month(),
            product="leche",
            quantity=Decimal("10.00"),
            unit_price=Decimal("3.00"),
            total=Decimal("30.00"),
        )
        resp = _api(admin).get(SUMMARY_URL)
        assert resp.data["ingresos_mes"] == 30.0

    def test_dashboard_ignores_deleted_rows(self, deleted_world):
        _, admin = deleted_world
        resp = _api(admin).get(DASHBOARD_URL)
        assert resp.status_code == 200
        assert resp.data["animals_active"] == 0
        assert resp.data["animals_this_month"] == 0
        assert resp.data["supplies_low_stock"] == 0
        assert resp.data["vaccines_expired"] == 0
        assert resp.data["vaccines_due_soon"] == 0
        assert resp.data["production_this_month"] == {}
