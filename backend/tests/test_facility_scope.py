"""Filtro `?facility=`: listados, dashboard y finanzas acotados a una sede."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility
from finance.models import LossRecord, Purchase, Sale, Supplier
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

ANIMALS_URL = "/api/v1/animals/"
BATCHES_URL = "/api/v1/production/batches/"
SUPPLIES_URL = "/api/v1/inventory/supplies/"
TOOLS_URL = "/api/v1/inventory/tools/"
VACCINES_URL = "/api/v1/health/vaccines/"
DASHBOARD_URL = "/api/v1/dashboard/"
SUMMARY_URL = "/api/v1/finance/summary/"
STATEMENTS_URL = "/api/v1/finance/statements/"
PURCHASES_URL = "/api/v1/finance/purchases/"
LOSSES_URL = "/api/v1/finance/losses/"
SUPPLIERS_URL = "/api/v1/finance/suppliers/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


def _user(plan=Tenant.Plan.ENTERPRISE, tenant=None, role=User.Role.ADMIN):
    tenant = tenant or Tenant.objects.create(name=f"Farm-{plan}", plan=plan)
    user = User.objects.create_user(
        email=f"{plan}-{role}-{tenant.id}@test.com",
        password="pass1234",
        tenant=tenant,
        role=role,
    )
    return tenant, user


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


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


def _batch(tenant, facility=None, quantity="100.00", sale_price="2000.00"):
    return ProductionBatch.objects.create(
        tenant=tenant,
        date=date.today().replace(day=1),
        product_type="leche",
        quantity=Decimal(quantity),
        unit="L",
        sale_price=Decimal(sale_price),
        facility=facility,
    )


def _supplier(tenant, name="Proveedor Único"):
    return Supplier.objects.create(tenant=tenant, name=name)


def _purchase(tenant, supplier, facility=None, invoice="", total="10000.00"):
    return Purchase.objects.create(
        tenant=tenant,
        supplier=supplier,
        facility=facility,
        date=date.today(),
        invoice_number=invoice,
        total_amount=Decimal(total),
    )


def _loss(tenant, facility=None, cause=None, value="50000.00"):
    return LossRecord.objects.create(
        tenant=tenant,
        cause=cause or LossRecord.Cause.OTRO,
        estimated_value=Decimal(value),
        occurred_at=date.today(),
        facility=facility,
    )


@pytest.fixture
def scoped(db):
    """Tenant con dos sedes, un registro en cada una y uno sin sede."""
    tenant, user = _user()
    north = Facility.objects.create(tenant=tenant, name="Finca Norte")
    south = Facility.objects.create(tenant=tenant, name="Finca Sur")
    return tenant, user, north, south


@pytest.mark.django_db
class TestFacilityParamValidation:
    def test_unknown_facility_is_400_not_an_empty_list(self, scoped):
        _, user, _, _ = scoped
        resp = _api(user).get(ANIMALS_URL, {"facility": "0" * 32})
        assert resp.status_code == 400

    def test_malformed_uuid_is_400(self, scoped):
        _, user, _, _ = scoped
        assert _api(user).get(ANIMALS_URL, {"facility": "not-a-uuid"}).status_code == 400

    def test_facility_from_another_tenant_is_400(self, scoped):
        _, user, _, _ = scoped
        other_tenant, _ = _user(tenant=Tenant.objects.create(name="Ajena"))
        alien = Facility.objects.create(tenant=other_tenant, name="Ajena 1")
        resp = _api(user).get(ANIMALS_URL, {"facility": str(alien.id)})
        assert resp.status_code == 400

    def test_soft_deleted_facility_is_400(self, scoped):
        _, user, north, _ = scoped
        north.soft_delete()
        assert _api(user).get(ANIMALS_URL, {"facility": str(north.id)}).status_code == 400

    def test_no_param_returns_every_facility(self, scoped):
        tenant, user, north, south = scoped
        _animal(tenant, "A1", facility=north)
        _animal(tenant, "A2", facility=south)
        _animal(tenant, "A3")
        resp = _api(user).get(ANIMALS_URL)
        assert resp.status_code == 200
        assert len(_rows(resp.data)) == 3


@pytest.mark.django_db
class TestListFiltering:
    def test_animals_scoped_to_one_facility(self, scoped):
        tenant, user, north, south = scoped
        _animal(tenant, "A1", facility=north)
        _animal(tenant, "A2", facility=south)
        _animal(tenant, "A3")
        rows = _rows(_api(user).get(ANIMALS_URL, {"facility": str(north.id)}).data)
        assert [row["code"] for row in rows] == ["A1"]

    def test_animal_serializer_exposes_and_accepts_facility(self, scoped):
        tenant, user, north, _ = scoped
        resp = _api(user).post(
            ANIMALS_URL,
            {
                "code": "A9",
                "name": "Nueva",
                "type": "bovino",
                "breed": "Holstein",
                "birth_date": "2021-03-01",
                "weight_kg": "400.00",
                "location": "establo",
                "purchase_price": "1500000.00",
                "facility": str(north.id),
            },
            format="json",
        )
        assert resp.status_code == 201
        assert str(resp.data["facility"]) == str(north.id)

    def test_animal_rejects_a_facility_from_another_tenant(self, scoped):
        _, user, _, _ = scoped
        other_tenant, _ = _user(tenant=Tenant.objects.create(name="Ajena2"))
        alien = Facility.objects.create(tenant=other_tenant, name="Ajena 2")
        resp = _api(user).post(
            ANIMALS_URL,
            {
                "code": "A10",
                "name": "Nueva",
                "type": "bovino",
                "breed": "Holstein",
                "birth_date": "2021-03-01",
                "weight_kg": "400.00",
                "location": "establo",
                "purchase_price": "1500000.00",
                "facility": str(alien.id),
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_production_batches_scoped(self, scoped):
        tenant, user, north, south = scoped
        _batch(tenant, facility=north)
        _batch(tenant, facility=south)
        rows = _rows(_api(user).get(BATCHES_URL, {"facility": str(north.id)}).data)
        assert len(rows) == 1

    def test_supplies_scoped(self, scoped):
        tenant, user, north, south = scoped
        Supply.objects.create(
            tenant=tenant,
            name="Maíz",
            category="alimento",
            quantity=10,
            min_quantity=1,
            unit="kg",
            facility=north,
        )
        Supply.objects.create(
            tenant=tenant,
            name="Sal",
            category="alimento",
            quantity=10,
            min_quantity=1,
            unit="kg",
            facility=south,
        )
        rows = _rows(_api(user).get(SUPPLIES_URL, {"facility": str(north.id)}).data)
        assert [row["name"] for row in rows] == ["Maíz"]

    def test_vaccines_scoped_through_their_animal(self, scoped):
        tenant, user, north, south = scoped
        today = timezone.localdate()
        for facility, code in ((north, "A1"), (south, "A2")):
            VaccineRecord.objects.create(
                tenant=tenant,
                animal=_animal(tenant, code, facility=facility),
                vaccine_name="Vac",
                applied_at=timezone.now(),
                expires_at=today + timedelta(days=90),
            )
        rows = _rows(_api(user).get(VACCINES_URL, {"facility": str(north.id)}).data)
        assert len(rows) == 1

    def test_tools_scoped(self, scoped):
        tenant, user, north, south = scoped
        Tool.objects.create(tenant=tenant, name="Pala", facility=north)
        Tool.objects.create(tenant=tenant, name="Rastrillo", facility=south)
        rows = _rows(_api(user).get(TOOLS_URL, {"facility": str(north.id)}).data)
        assert [row["name"] for row in rows] == ["Pala"]


@pytest.mark.django_db
class TestDashboardScope:
    def test_metrics_count_only_the_requested_facility(self, scoped):
        tenant, user, north, south = scoped
        _animal(tenant, "A1", facility=north)
        _animal(tenant, "A2", facility=south)
        _animal(tenant, "A3")
        _batch(tenant, facility=north, quantity="10.00")
        _batch(tenant, facility=south, quantity="99.00")
        Supply.objects.create(
            tenant=tenant,
            name="Maíz",
            category="alimento",
            quantity=0,
            min_quantity=5,
            unit="kg",
            facility=north,
        )
        Supply.objects.create(
            tenant=tenant,
            name="Sal",
            category="alimento",
            quantity=0,
            min_quantity=5,
            unit="kg",
            facility=south,
        )

        resp = _api(user).get(DASHBOARD_URL, {"facility": str(north.id)})
        assert resp.status_code == 200
        assert resp.data["animals_active"] == 1
        assert resp.data["supplies_low_stock"] == 1
        assert resp.data["production_this_month"] == {"leche": 10.0}

    def test_consolidated_still_counts_everything(self, scoped):
        tenant, user, north, south = scoped
        _animal(tenant, "A1", facility=north)
        _animal(tenant, "A2", facility=south)
        _animal(tenant, "A3")
        resp = _api(user).get(DASHBOARD_URL)
        assert resp.data["animals_active"] == 3

    def test_vaccines_follow_the_facility_of_their_animal(self, scoped):
        tenant, user, north, south = scoped
        today = timezone.localdate()
        VaccineRecord.objects.create(
            tenant=tenant,
            animal=_animal(tenant, "A1", facility=north),
            vaccine_name="Vac",
            applied_at=timezone.now(),
            expires_at=today - timedelta(days=1),
        )
        VaccineRecord.objects.create(
            tenant=tenant,
            animal=_animal(tenant, "A2", facility=south),
            vaccine_name="Vac",
            applied_at=timezone.now(),
            expires_at=today - timedelta(days=1),
        )
        resp = _api(user).get(DASHBOARD_URL, {"facility": str(north.id)})
        assert resp.data["vaccines_expired"] == 1

    def test_unknown_facility_is_400(self, scoped):
        _, user, _, _ = scoped
        assert _api(user).get(DASHBOARD_URL, {"facility": "0" * 32}).status_code == 400


def _sale(tenant, facility, quantity, unit_price):
    """A registered sale of a batch: the only source of revenue."""
    batch = ProductionBatch.objects.create(
        tenant=tenant,
        facility=facility,
        date=date.today(),
        batch_code=f"L-{ProductionBatch.objects.filter(tenant=tenant).count() + 1}",
        product_type="leche",
        quantity=Decimal(quantity),
        unit="L",
    )
    return Sale.objects.create(
        tenant=tenant,
        facility=facility,
        batch=batch,
        date=date.today(),
        product="leche",
        quantity=Decimal(quantity),
        unit_price=Decimal(unit_price),
        total=Decimal(quantity) * Decimal(unit_price),
    )


@pytest.mark.django_db
class TestFinanceScope:
    def test_summary_revenue_scoped_to_the_facility(self, scoped):
        tenant, user, north, south = scoped
        _sale(tenant, facility=north, quantity="100.00", unit_price="2000.00")
        _sale(tenant, facility=south, quantity="500.00", unit_price="2000.00")
        resp = _api(user).get(SUMMARY_URL, {"facility": str(north.id)})
        assert resp.status_code == 200
        assert resp.data["ingresos_mes"] == 200000.0
        assert resp.data["facility"] == str(north.id)

    def test_summary_without_facility_is_consolidated(self, scoped):
        tenant, user, north, south = scoped
        _sale(tenant, facility=north, quantity="100.00", unit_price="2000.00")
        _sale(tenant, facility=south, quantity="500.00", unit_price="2000.00")
        resp = _api(user).get(SUMMARY_URL)
        assert resp.data["ingresos_mes"] == 1200000.0
        assert resp.data["facility"] is None

    def test_equity_only_counts_the_facility_livestock(self, scoped):
        tenant, user, north, south = scoped
        _animal(tenant, "A1", facility=north, price="1000.00")
        _animal(tenant, "A2", facility=south, price="7000.00")
        resp = _api(user).get(SUMMARY_URL, {"facility": str(north.id)})
        assert resp.data["valor_hato"] == 1000.0

    def test_losses_scoped_to_the_facility(self, scoped):
        tenant, user, north, south = scoped
        LossRecord.objects.create(
            tenant=tenant,
            cause=LossRecord.Cause.MORTALIDAD,
            estimated_value=Decimal("50000.00"),
            occurred_at=date.today(),
            facility=north,
        )
        LossRecord.objects.create(
            tenant=tenant,
            cause=LossRecord.Cause.ROBO,
            estimated_value=Decimal("90000.00"),
            occurred_at=date.today(),
            facility=south,
        )
        resp = _api(user).get(SUMMARY_URL, {"facility": str(north.id)})
        assert resp.data["perdidas"] == 50000.0

    def test_records_without_facility_only_show_consolidated(self, scoped):
        tenant, user, north, _ = scoped
        _sale(tenant, facility=None, quantity="100.00", unit_price="2000.00")
        scoped_resp = _api(user).get(SUMMARY_URL, {"facility": str(north.id)})
        assert scoped_resp.data["ingresos_mes"] == 0.0
        assert _api(user).get(SUMMARY_URL).data["ingresos_mes"] == 200000.0

    def test_statements_history_takes_the_facility_param(self, scoped):
        """El histórico también se guarda por sede: `?facility=` ya no es un 400 y
        lista solo las filas de esa sede."""
        _, user, north, _ = scoped
        resp = _api(user).get(STATEMENTS_URL, {"facility": str(north.id)})
        assert resp.status_code == 200
        assert [row["facility"] for row in _rows(resp.data)] == [north.id]

    def test_statements_history_still_works_without_it(self, scoped):
        _, user, _, _ = scoped
        assert _api(user).get(STATEMENTS_URL).status_code == 200

    def test_statement_detail_with_the_param_only_serves_rows_of_that_facility(self, scoped):
        """Con `?facility=` el detalle busca entre las filas de esa sede: la
        fila consolidada no sale bajo el nombre de una sede (404)."""
        _, user, north, _ = scoped
        api = _api(user)
        consolidated_id = _rows(api.get(STATEMENTS_URL).data)[0]["id"]
        north_id = _rows(api.get(STATEMENTS_URL, {"facility": str(north.id)}).data)[0]["id"]

        wrong = api.get(f"{STATEMENTS_URL}{consolidated_id}/", {"facility": str(north.id)})
        assert wrong.status_code == 404
        right = api.get(f"{STATEMENTS_URL}{north_id}/", {"facility": str(north.id)})
        assert right.status_code == 200
        assert right.data["facility"] == north.id

    def test_statement_detail_rejects_a_bad_facility_value_like_the_list(self, scoped):
        # La sede se valida igual que en el listado: un uuid ajeno o mal formado es 400.
        _, user, _, _ = scoped
        api = _api(user)
        statement_id = _rows(api.get(STATEMENTS_URL).data)[0]["id"]
        for value in ("no-es-un-uuid", "00000000-0000-0000-0000-000000000000"):
            resp = api.get(f"{STATEMENTS_URL}{statement_id}/", {"facility": value})
            assert resp.status_code == 400, value
            assert (
                resp.data["detail"] == api.get(STATEMENTS_URL, {"facility": value}).data["detail"]
            )

    def test_statement_detail_still_works_without_the_param(self, scoped):
        _, user, _, _ = scoped
        api = _api(user)
        statement_id = _rows(api.get(STATEMENTS_URL).data)[0]["id"]
        assert api.get(f"{STATEMENTS_URL}{statement_id}/").status_code == 200
        # Un parámetro vacío no es un filtro, igual que en el listado.
        assert api.get(f"{STATEMENTS_URL}{statement_id}/", {"facility": ""}).status_code == 200


@pytest.mark.django_db
class TestFinanceCrudScope:
    """`/purchases/` y `/losses/` tienen columna de sede; `/suppliers/` no."""

    def test_purchases_scoped_to_one_facility(self, scoped):
        tenant, user, north, south = scoped
        supplier = _supplier(tenant)
        _purchase(tenant, supplier, facility=north, invoice="F-NORTE")
        _purchase(tenant, supplier, facility=south, invoice="F-SUR")
        _purchase(tenant, supplier, invoice="F-SIN-SEDE")
        rows = _rows(_api(user).get(PURCHASES_URL, {"facility": str(north.id)}).data)
        assert [row["invoice_number"] for row in rows] == ["F-NORTE"]

    def test_purchases_without_the_param_are_consolidated(self, scoped):
        tenant, user, north, south = scoped
        supplier = _supplier(tenant)
        _purchase(tenant, supplier, facility=north, invoice="F-NORTE")
        _purchase(tenant, supplier, facility=south, invoice="F-SUR")
        _purchase(tenant, supplier, invoice="F-SIN-SEDE")
        assert len(_rows(_api(user).get(PURCHASES_URL).data)) == 3

    def test_purchases_unknown_facility_is_400(self, scoped):
        _, user, _, _ = scoped
        assert _api(user).get(PURCHASES_URL, {"facility": "0" * 32}).status_code == 400

    def test_losses_list_scoped_to_one_facility(self, scoped):
        tenant, user, north, south = scoped
        _loss(tenant, facility=north, cause=LossRecord.Cause.MORTALIDAD)
        _loss(tenant, facility=south, cause=LossRecord.Cause.ROBO)
        _loss(tenant, cause=LossRecord.Cause.CLIMA)
        rows = _rows(_api(user).get(LOSSES_URL, {"facility": str(north.id)}).data)
        assert [row["cause"] for row in rows] == [LossRecord.Cause.MORTALIDAD]

    def test_losses_list_without_the_param_is_consolidated(self, scoped):
        tenant, user, north, south = scoped
        _loss(tenant, facility=north, cause=LossRecord.Cause.MORTALIDAD)
        _loss(tenant, facility=south, cause=LossRecord.Cause.ROBO)
        _loss(tenant, cause=LossRecord.Cause.CLIMA)
        assert len(_rows(_api(user).get(LOSSES_URL).data)) == 3

    def test_losses_unknown_facility_is_400(self, scoped):
        _, user, _, _ = scoped
        assert _api(user).get(LOSSES_URL, {"facility": "0" * 32}).status_code == 400

    def test_suppliers_are_company_wide_and_ignore_the_param(self, scoped):
        tenant, user, north, _ = scoped
        _supplier(tenant, name="Agroinsumos")
        _supplier(tenant, name="Veterinaria Central")
        resp = _api(user).get(SUPPLIERS_URL, {"facility": str(north.id)})
        assert resp.status_code == 200
        assert len(_rows(resp.data)) == 2


@pytest.mark.django_db
class TestPersistenceGuard:
    def test_a_facility_statement_is_persisted_in_its_own_row(self, scoped):
        """Antes un statement por sede no se podía guardar (pisaba el consolidado).
        Ahora tiene su fila, y guardarla no toca la consolidada."""
        from finance.models import FinancialStatement
        from finance.services import current_month_bounds, generate_statement

        tenant, _, north, _ = scoped
        start, end = current_month_bounds()
        _batch(tenant, facility=north, quantity="10.00", sale_price="100.00")
        _batch(tenant, facility=None, quantity="1.00", sale_price="7.00")
        consolidated = generate_statement(tenant, start, end, "enterprise", persist=True)

        scoped_stmt = generate_statement(
            tenant, start, end, "enterprise", persist=True, facility=north
        )

        assert scoped_stmt.pk != consolidated.pk
        assert scoped_stmt.facility_id == north.id
        assert scoped_stmt.revenue_total == Decimal("0.00")
        consolidated.refresh_from_db()
        assert consolidated.facility_id is None
        assert consolidated.revenue_total == Decimal("0.00")
        assert FinancialStatement.objects.for_tenant(tenant).count() == 2
