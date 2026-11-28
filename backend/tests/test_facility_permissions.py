"""`UserFacilityPermission` como autorización, no solo como dato.

Hasta ahora la tabla existía y se podía poblar, pero ningún endpoint la leía: la
landing vendía "permisos por sede" en Profesional y un usuario asignado a la
sede A veía la B entera. Estos tests fijan la regla en los dos sentidos, que es
lo que la hace usable: sin filas asignadas se sigue viendo el consolidado, y con
filas asignadas se ve solo eso.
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
from crops.models import Crop
from facilities.models import Facility, UserFacilityPermission
from finance.models import Purchase, Sale, Supplier
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool
from production.models import ProductionBatch

ANIMALS_URL = "/api/v1/animals/"
CROPS_URL = "/api/v1/crops/"
BATCHES_URL = "/api/v1/production/batches/"
SUPPLIES_URL = "/api/v1/inventory/supplies/"
TOOLS_URL = "/api/v1/inventory/tools/"
MOVEMENTS_URL = "/api/v1/inventory/movements/"
VACCINES_URL = "/api/v1/health/vaccines/"
DASHBOARD_URL = "/api/v1/dashboard/"
SUMMARY_URL = "/api/v1/finance/summary/"
STATEMENTS_URL = "/api/v1/finance/statements/"
PURCHASES_URL = "/api/v1/finance/purchases/"
SUPPLY_STATS_URL = "/api/v1/inventory/supplies/stats/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


def _codes(resp):
    return {r["code"] for r in _rows(resp.data)}


@pytest.fixture
def world(db):
    """Un tenant con dos sedes y un registro de cada tipo en cada una."""
    tenant = Tenant.objects.create(name="Finca Dos Sedes", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")

    boss = User.objects.create_user(
        email="boss@dos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    scoped = User.objects.create_user(
        email="scoped@dos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)

    for facility, tag in ((a, "A"), (b, "B")):
        Animal.objects.create(
            tenant=tenant,
            code=f"AN-{tag}",
            name=f"Animal {tag}",
            type="bovino",
            breed="Holstein",
            birth_date=date(2020, 1, 15),
            weight_kg=Decimal("500.00"),
            location="establo",
            purchase_price=Decimal("1000.00"),
            facility=facility,
        )
        Crop.objects.create(
            tenant=tenant,
            code=f"CU-{tag}",
            type="bebidas",
            variety=f"Variedad {tag}",
            area_hectares=Decimal("2.00"),
            planting_date=date(2025, 3, 1),
            facility=facility,
        )
        batch = ProductionBatch.objects.create(
            tenant=tenant,
            batch_code=f"LT-{tag}",
            product_type="leche",
            quantity=Decimal("100.00"),
            unit="L",
            sale_price=Decimal("5.00"),
            date=date.today().replace(day=1),
            facility=facility,
        )
        Sale.objects.create(
            tenant=tenant,
            facility=facility,
            batch=batch,
            date=date.today().replace(day=1),
            product="leche",
            quantity=Decimal("100.00"),
            unit_price=Decimal("5.00"),
            total=Decimal("500.00"),
        )
        Supply.objects.create(
            tenant=tenant,
            code=f"IN-{tag}",
            name=f"Insumo {tag}",
            category="alimento",
            quantity=Decimal("10.00"),
            min_quantity=Decimal("1.00"),
            unit="kg",
            unit_cost=Decimal("2.00"),
            facility=facility,
        )
        Tool.objects.create(
            tenant=tenant,
            code=f"HE-{tag}",
            name=f"Herramienta {tag}",
            purchase_cost=Decimal("50.00"),
            facility=facility,
        )

    # Sin sede propia: la vacuna la hereda del animal.
    for tag in ("A", "B"):
        VaccineRecord.objects.create(
            tenant=tenant,
            animal=Animal.objects.get(tenant=tenant, code=f"AN-{tag}"),
            vaccine_name=f"Vacuna {tag}",
            applied_at=timezone.now(),
            expires_at=timezone.localdate() + timedelta(days=60),
            treatment_cost=Decimal("10.00"),
        )

    supplier = Supplier.objects.create(tenant=tenant, name="Proveedor Único")
    for facility, tag in ((a, "A"), (b, "B")):
        Purchase.objects.create(
            tenant=tenant,
            supplier=supplier,
            date=date.today(),
            invoice_number=f"F-{tag}",
            total_amount=Decimal("100.00"),
            facility=facility,
        )

    return {"tenant": tenant, "a": a, "b": b, "boss": boss, "scoped": scoped}


@pytest.mark.django_db
class TestUnscopedUserStillSeesEverything:
    """Sin permisos asignados nada cambia: es el caso normal y no debe regresionar."""

    @pytest.mark.parametrize("url", [ANIMALS_URL, CROPS_URL, BATCHES_URL, SUPPLIES_URL, TOOLS_URL])
    def test_user_without_permissions_sees_both_facilities(self, world, url):
        resp = _api(world["boss"]).get(url)
        assert resp.status_code == 200
        assert len(_rows(resp.data)) == 2

    def test_user_without_permissions_sees_the_consolidated_dashboard(self, world):
        resp = _api(world["boss"]).get(DASHBOARD_URL)
        assert resp.status_code == 200
        assert resp.data["animals_active"] == 2

    def test_user_without_permissions_can_read_the_statements_history(self, world):
        resp = _api(world["boss"]).get(STATEMENTS_URL)
        assert resp.status_code == 200


@pytest.mark.django_db
class TestScopedUserOnlySeesTheirFacility:
    @pytest.mark.parametrize(
        "url,mine,theirs",
        [
            (ANIMALS_URL, "AN-A", "AN-B"),
            (CROPS_URL, "CU-A", "CU-B"),
            (SUPPLIES_URL, "IN-A", "IN-B"),
            (TOOLS_URL, "HE-A", "HE-B"),
        ],
    )
    def test_listing_hides_the_other_facility(self, world, url, mine, theirs):
        resp = _api(world["scoped"]).get(url)
        assert resp.status_code == 200
        assert _codes(resp) == {mine}
        assert theirs not in _codes(resp)

    def test_batches_are_scoped(self, world):
        resp = _api(world["scoped"]).get(BATCHES_URL)
        assert resp.status_code == 200
        assert {r["batch_code"] for r in _rows(resp.data)} == {"LT-A"}

    def test_vaccines_follow_the_animal_facility(self, world):
        resp = _api(world["scoped"]).get(VACCINES_URL)
        assert resp.status_code == 200
        names = {r["vaccine_name"] for r in _rows(resp.data)}
        assert names == {"Vacuna A"}

    def test_purchases_are_scoped(self, world):
        resp = _api(world["scoped"]).get(PURCHASES_URL)
        assert resp.status_code == 200
        invoices = {r["invoice_number"] for r in _rows(resp.data)}
        assert invoices == {"F-A"}

    def test_dashboard_counts_only_the_permitted_facility(self, world):
        resp = _api(world["scoped"]).get(DASHBOARD_URL)
        assert resp.status_code == 200
        assert resp.data["animals_active"] == 1

    def test_supply_stats_are_scoped(self, world):
        resp = _api(world["scoped"]).get(SUPPLY_STATS_URL)
        assert resp.status_code == 200
        # Un solo insumo de 10 unidades en la sede A, no los dos.
        assert sum(resp.data["data"]) == 10.0

    def test_finance_summary_counts_only_the_permitted_facility(self, world):
        resp = _api(world["scoped"]).get(SUMMARY_URL)
        assert resp.status_code == 200
        # Una venta de 100 × 5 en la sede A; el consolidado sería 1000.
        assert resp.data["ingresos_mes"] == 500.0

    def test_asking_for_a_forbidden_facility_returns_nothing_not_its_data(self, world):
        resp = _api(world["scoped"]).get(ANIMALS_URL, {"facility": str(world["b"].id)})
        assert resp.status_code == 200
        assert _rows(resp.data) == []

    def test_stock_movements_follow_the_supply_facility(self, world):
        tenant = world["tenant"]
        for tag in ("A", "B"):
            StockMovement.objects.create(
                tenant=tenant,
                supply=Supply.objects.get(tenant=tenant, code=f"IN-{tag}"),
                user=world["boss"],
                tipo=StockMovement.Tipo.ENTRADA,
                cantidad=Decimal("1.00"),
                cantidad_anterior=Decimal("10.00"),
                cantidad_nueva=Decimal("11.00"),
            )
        resp = _api(world["scoped"]).get(MOVEMENTS_URL)
        assert resp.status_code == 200
        assert len(_rows(resp.data)) == 1

    def test_the_consolidated_statements_history_is_refused_outright(self, world):
        """No se sirve recortado: la tabla no tiene columna de sede."""
        resp = _api(world["scoped"]).get(STATEMENTS_URL)
        assert resp.status_code == 403
        assert "sedes" in resp.data["detail"]

    def test_a_single_statement_is_refused_by_id_too(self, world):
        """Negar solo el listado dejaba la puerta de atrás abierta: el detalle
        sirve la misma fila consolidada, y su id sale del listado de cualquier
        compañero sin restricción de sede."""
        listed = _api(world["boss"]).get(STATEMENTS_URL)
        assert listed.status_code == 200
        statement_id = _rows(listed.data)[0]["id"]

        resp = _api(world["scoped"]).get(f"{STATEMENTS_URL}{statement_id}/")
        assert resp.status_code == 403
        assert "sedes" in resp.data["detail"]
        # Misma regla, mismo texto que el listado.
        assert resp.data["detail"] == _api(world["scoped"]).get(STATEMENTS_URL).data["detail"]


@pytest.mark.django_db
class TestRecordsWithoutFacility:
    def test_unassigned_records_are_hidden_from_a_scoped_user(self, world):
        """Falla cerrado: sin sede el registro es del consolidado, y el
        consolidado es justo lo que este usuario no tiene."""
        tenant = world["tenant"]
        Animal.objects.create(
            tenant=tenant,
            code="AN-SIN",
            name="Sin sede",
            type="bovino",
            breed="Holstein",
            birth_date=date(2020, 1, 15),
            weight_kg=Decimal("500.00"),
            location="establo",
            purchase_price=Decimal("1000.00"),
            facility=None,
        )

        assert "AN-SIN" in _codes(_api(world["boss"]).get(ANIMALS_URL))
        assert "AN-SIN" not in _codes(_api(world["scoped"]).get(ANIMALS_URL))


@pytest.mark.django_db
class TestPermissionsDoNotCrossTenants:
    def test_a_permission_in_another_tenant_does_not_leak(self, world):
        """El recorte por sede se suma al de tenant, nunca lo sustituye."""
        other = Tenant.objects.create(name="Otra Finca", plan="enterprise")
        other_facility = Facility.objects.create(tenant=other, name="Sede Ajena")
        Animal.objects.create(
            tenant=other,
            code="AN-AJENO",
            name="Ajeno",
            type="bovino",
            breed="Holstein",
            birth_date=date(2020, 1, 15),
            weight_kg=Decimal("500.00"),
            location="establo",
            purchase_price=Decimal("1000.00"),
            facility=other_facility,
        )

        resp = _api(world["scoped"]).get(ANIMALS_URL)
        assert "AN-AJENO" not in _codes(resp)
