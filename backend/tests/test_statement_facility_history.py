"""Histórico de P&L por sede: `/finance/statements/` y `/finance/statements/range/`
con `?facility=`.

La regla que fijan estos tests: hay dos clases de fila, la consolidada
(`facility IS NULL`) y la de una sede, y nunca se mezclan ni se pisan. Sin
`?facility=` todo responde como antes de que existiera la columna.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility, UserFacilityPermission
from facilities.services import delete_facility
from finance.models import FinancialStatement, LossRecord, Purchase, Supplier
from finance.services import (
    STATEMENTS_FACILITY_NOT_PERMITTED,
    STATEMENTS_SCOPED_USER_DENIED,
    current_month_bounds,
    generate_statement,
)
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool
from production.models import ProductionBatch

STATEMENTS_URL = "/api/v1/finance/statements/"
RANGE_URL = "/api/v1/finance/statements/range/"
SUMMARY_URL = "/api/v1/finance/summary/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


def _month():
    """El mes en curso tal como lo ve el backend (fecha local de Bogotá)."""
    return current_month_bounds()


def _range_params(facility=None):
    start, _ = _month()
    params = {"start": start.isoformat(), "end": timezone.localdate().isoformat()}
    if facility is not None:
        params["facility"] = str(facility.id)
    return params


def _operations(tenant, facility, tag, k, supplier):
    """Un registro de cada fuente del P&L, con fecha del mes en curso. `k` escala
    los montos para que la suma de dos alcances no coincida por azar con un tercero."""
    k = Decimal(k)
    first, _ = _month()
    ProductionBatch.objects.create(
        tenant=tenant,
        facility=facility,
        batch_code=f"LT-{tag}",
        product_type="leche",
        quantity=Decimal("100.00"),
        unit="L",
        sale_price=Decimal("5.00") * k,
        cost=Decimal("40.00") * k,
        date=first,
    )
    kept = Animal.objects.create(
        tenant=tenant,
        facility=facility,
        code=f"AN-{tag}",
        name=f"Animal {tag}",
        type="bovino",
        breed="Holstein",
        birth_date=first - timedelta(days=900),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal("1000.00") * k,
        acquired_at=first,
    )
    Animal.objects.create(
        tenant=tenant,
        facility=facility,
        code=f"AV-{tag}",
        name=f"Vendido {tag}",
        type="bovino",
        breed="Holstein",
        birth_date=first - timedelta(days=900),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal("300.00") * k,
        acquired_at=first - timedelta(days=400),
        exit_reason=Animal.ExitReason.VENTA,
        sale_value=Decimal("800.00") * k,
        exited_at=first,
    )
    Crop.objects.create(
        tenant=tenant,
        facility=facility,
        code=f"CU-{tag}",
        type="maiz",
        area_hectares=Decimal("1.00"),
        planting_date=first,
        planting_cost=Decimal("60.00") * k,
        maintenance_cost=Decimal("15.00") * k,
    )
    VaccineRecord.objects.create(
        tenant=tenant,
        animal=kept,
        vaccine_name=f"Vacuna {tag}",
        applied_at=timezone.now(),
        expires_at=timezone.localdate() + timedelta(days=90),
        treatment_cost=Decimal("12.00") * k,
    )
    supply = Supply.objects.create(
        tenant=tenant,
        facility=facility,
        code=f"IN-{tag}",
        name=f"Insumo {tag}",
        category="alimento",
        quantity=Decimal("10.000"),
        min_quantity=Decimal("1.000"),
        unit="kg",
        unit_cost=Decimal("2.00") * k,
    )
    StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=Decimal("10.000"),
        cantidad_anterior=Decimal("0"),
        cantidad_nueva=Decimal("10.000"),
        unit_cost=Decimal("2.00") * k,
    )
    Purchase.objects.create(
        tenant=tenant,
        supplier=supplier,
        facility=facility,
        date=first,
        invoice_number=f"F-{tag}",
        total_amount=Decimal("30.00") * k,
    )
    Tool.objects.create(
        tenant=tenant,
        facility=facility,
        code=f"HE-{tag}",
        name=f"Herramienta {tag}",
        purchase_cost=Decimal("100.00") * k,
        last_maintenance=first,
        maintenance_cost=Decimal("20.00") * k,
    )
    LossRecord.objects.create(
        tenant=tenant,
        facility=facility,
        cause=LossRecord.Cause.OTRO,
        estimated_value=Decimal("10.00") * k,
        occurred_at=first,
    )


def _build_world(plan="enterprise"):
    """Tenant con dos sedes (A x1, B x10), registros sin sede (x100), un admin, un
    operador sin restricción y uno acotado a la sede A."""
    tenant = Tenant.objects.create(name=f"Finca Histórico {plan}", plan=plan)
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    supplier = Supplier.objects.create(tenant=tenant, name="Proveedor")
    _operations(tenant, a, "A", 1, supplier)
    _operations(tenant, b, "B", 10, supplier)
    _operations(tenant, None, "SIN", 100, supplier)

    def user(name, role):
        return User.objects.create_user(
            email=f"{name}@{plan}.historico.com", password="pass1234", tenant=tenant, role=role
        )

    boss = user("boss", User.Role.ADMIN)
    free = user("free", User.Role.OPERATOR)
    scoped = user("scoped", User.Role.OPERATOR)
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    return {"tenant": tenant, "a": a, "b": b, "boss": boss, "free": free, "scoped": scoped}


@pytest.fixture
def world(db):
    return _build_world()


def _list(user, facility=None):
    params = {"facility": str(facility.id)} if facility is not None else {}
    return _api(user).get(STATEMENTS_URL, params)


def _only_row(user, facility=None):
    resp = _list(user, facility)
    assert resp.status_code == 200, resp.data
    rows = _rows(resp.data)
    assert len(rows) == 1
    return rows[0]


# Ingresos de una sede con k=1: lote 100 x 5 + venta de animal 800.
REVENUE_A = Decimal("1300.00")
REVENUE_B = REVENUE_A * 10
REVENUE_ALL = REVENUE_A * 111


@pytest.mark.django_db
class TestConsolidatedHistoryIsUnchanged:
    """Sin `?facility=` el histórico es el consolidado de siempre, haya o no filas
    de sede guardadas al lado."""

    def test_list_creates_only_the_consolidated_row(self, world):
        row = _only_row(world["boss"])
        assert row["facility"] is None
        assert Decimal(row["revenue_total"]) == REVENUE_ALL
        stored = FinancialStatement.objects.for_tenant(world["tenant"]).get()
        assert stored.facility_id is None

    def test_list_never_shows_facility_rows(self, world):
        _list(world["boss"], world["a"])
        _list(world["boss"], world["b"])
        rows = _rows(_list(world["boss"]).data)
        assert [row["facility"] for row in rows] == [None]
        assert Decimal(rows[0]["revenue_total"]) == REVENUE_ALL

    def test_consolidated_figures_do_not_depend_on_facility_rows(self, world):
        before = _only_row(world["boss"])
        _list(world["boss"], world["a"])
        after = _only_row(world["boss"])
        assert before["id"] == after["id"]
        skip = {"generated_at"}
        assert {k: v for k, v in before.items() if k not in skip} == {
            k: v for k, v in after.items() if k not in skip
        }

    def test_detail_of_the_consolidated_row(self, world):
        row = _only_row(world["boss"])
        for user in (world["boss"], world["free"]):
            resp = _api(user).get(f"{STATEMENTS_URL}{row['id']}/")
            assert resp.status_code == 200
            assert resp.data["facility"] is None
            assert resp.data["revenue_total"] == row["revenue_total"]

    def test_range_without_the_param_is_consolidated_and_not_persisted(self, world):
        resp = _api(world["boss"]).get(RANGE_URL, _range_params())
        assert resp.status_code == 200
        assert resp.data["facility"] is None
        assert Decimal(resp.data["revenue_total"]) == REVENUE_ALL
        assert FinancialStatement.objects.count() == 0

    def test_restricted_user_is_still_denied_everywhere(self, world):
        consolidated_id = _only_row(world["boss"])["id"]
        api = _api(world["scoped"])
        answers = [
            api.get(STATEMENTS_URL),
            api.get(f"{STATEMENTS_URL}{consolidated_id}/"),
            api.get(RANGE_URL, _range_params()),
        ]
        for resp in answers:
            assert resp.status_code == 403
            assert resp.data["detail"] == STATEMENTS_SCOPED_USER_DENIED
        # El texto ya no manda a /finance/summary/: el histórico de sus sedes existe.
        assert "?facility=" in STATEMENTS_SCOPED_USER_DENIED
        assert "summary" not in STATEMENTS_SCOPED_USER_DENIED

    def test_a_refused_consolidated_list_writes_nothing(self, world):
        assert _list(world["scoped"]).status_code == 403
        assert FinancialStatement.objects.count() == 0

    def test_an_empty_param_is_the_consolidated_history(self, world):
        resp = _api(world["boss"]).get(STATEMENTS_URL, {"facility": ""})
        assert resp.status_code == 200
        assert [row["facility"] for row in _rows(resp.data)] == [None]

    def test_unrestricted_operator_reads_the_consolidated_history(self, world):
        assert _only_row(world["free"])["facility"] is None

    def test_admin_with_a_permission_row_is_not_restricted(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        assert _only_row(world["boss"])["facility"] is None
        assert _only_row(world["boss"], world["b"])["facility"] == world["b"].id


@pytest.mark.django_db
class TestFacilityHistory:
    def test_list_creates_only_that_facility_row(self, world):
        row = _only_row(world["boss"], world["a"])
        assert row["facility"] == world["a"].id
        assert Decimal(row["revenue_total"]) == REVENUE_A
        stored = FinancialStatement.objects.for_tenant(world["tenant"]).get()
        assert stored.facility_id == world["a"].id
        assert (stored.period_start, stored.period_end) == _month()
        assert stored.period_type == FinancialStatement.PeriodType.MENSUAL

    def test_listing_again_updates_the_same_row_and_no_other(self, world):
        tenant, a, b = world["tenant"], world["a"], world["b"]
        consolidated = _only_row(world["boss"])
        other = _only_row(world["boss"], b)
        first = _only_row(world["boss"], a)
        stamps = {
            row.pk: row.updated_at
            for row in FinancialStatement.objects.for_tenant(tenant).exclude(facility=a)
        }

        ProductionBatch.objects.create(
            tenant=tenant,
            facility=a,
            product_type="queso",
            quantity=Decimal("1.00"),
            unit="kg",
            sale_price=Decimal("77.00"),
            date=_month()[0],
        )
        second = _only_row(world["boss"], a)

        assert second["id"] == first["id"]
        assert Decimal(second["revenue_total"]) == REVENUE_A + Decimal("77.00")
        assert FinancialStatement.objects.for_tenant(tenant).count() == 3
        # Ni la fila consolidada ni la de la otra sede se tocaron.
        untouched = FinancialStatement.objects.for_tenant(tenant).exclude(facility=a)
        assert {row.pk: row.updated_at for row in untouched} == stamps
        assert {str(row.pk): row.revenue_total for row in untouched} == {
            consolidated["id"]: REVENUE_ALL,
            other["id"]: REVENUE_B,
        }

    def test_listing_the_consolidated_history_never_touches_a_facility_row(self, world):
        tenant, a = world["tenant"], world["a"]
        _only_row(world["boss"], a)
        stored = FinancialStatement.objects.for_tenant(tenant).get(facility=a)
        ProductionBatch.objects.create(
            tenant=tenant,
            facility=a,
            product_type="queso",
            quantity=Decimal("1.00"),
            unit="kg",
            sale_price=Decimal("77.00"),
            date=_month()[0],
        )

        consolidated = _only_row(world["boss"])

        assert Decimal(consolidated["revenue_total"]) == REVENUE_ALL + Decimal("77.00")
        fresh = FinancialStatement.objects.for_tenant(tenant).get(facility=a)
        assert fresh.updated_at == stored.updated_at
        assert fresh.revenue_total == REVENUE_A

    def test_two_facilities_and_the_consolidated_row_coexist_for_the_month(self, world):
        a_row = _only_row(world["boss"], world["a"])
        b_row = _only_row(world["boss"], world["b"])
        all_row = _only_row(world["boss"])

        assert len({a_row["id"], b_row["id"], all_row["id"]}) == 3
        assert {a_row["period_start"], b_row["period_start"], all_row["period_start"]} == {
            _month()[0].isoformat()
        }
        assert Decimal(a_row["revenue_total"]) == REVENUE_A
        assert Decimal(b_row["revenue_total"]) == REVENUE_B
        assert Decimal(all_row["revenue_total"]) == REVENUE_ALL
        assert FinancialStatement.objects.for_tenant(world["tenant"]).count() == 3

    def test_facilities_do_not_have_to_add_up_to_the_consolidated_row(self, world):
        """Un registro sin sede solo cuenta en el consolidado."""
        a_row = _only_row(world["boss"], world["a"])
        b_row = _only_row(world["boss"], world["b"])
        all_row = _only_row(world["boss"])
        by_facility = Decimal(a_row["net_profit"]) + Decimal(b_row["net_profit"])
        assert by_facility != Decimal(all_row["net_profit"])
        assert Decimal(all_row["revenue_total"]) - (REVENUE_A + REVENUE_B) == REVENUE_A * 100

    def test_earlier_months_of_a_facility_are_listed_with_it_only(self, world):
        tenant, a, b = world["tenant"], world["a"], world["b"]
        start, _ = _month()
        last_end = start - timedelta(days=1)
        last_start = last_end.replace(day=1)
        for facility, revenue in ((a, "11.00"), (b, "22.00"), (None, "33.00")):
            FinancialStatement.objects.create(
                tenant=tenant,
                facility=facility,
                period_start=last_start,
                period_end=last_end,
                period_type=FinancialStatement.PeriodType.MENSUAL,
                plan_level=FinancialStatement.PlanLevel.ENTERPRISE,
                revenue_total=Decimal(revenue),
            )

        def history(facility):
            rows = _rows(_list(world["boss"], facility).data)
            return [(row["period_start"], row["facility"], row["revenue_total"]) for row in rows]

        assert history(a) == [
            (start.isoformat(), a.id, f"{REVENUE_A}"),
            (last_start.isoformat(), a.id, "11.00"),
        ]
        assert history(b)[1] == (last_start.isoformat(), b.id, "22.00")
        assert history(None)[1] == (last_start.isoformat(), None, "33.00")

    def test_plan_rules_apply_to_a_facility_row_too(self, db):
        world = _build_world("semilla")
        row = _only_row(world["boss"], world["a"])
        assert row["plan_level"] == "semilla"
        assert "supply_expenses" in row
        assert "tool_expenses" not in row
        assert "loss_total" not in row
        assert "tools_value" not in row

    def test_the_json_carries_the_facility_id_or_null(self, world):
        """Lo que lee el cliente: `facility` es el id en texto, o `null` en el consolidado."""
        api = _api(world["boss"])
        scoped_row = api.get(STATEMENTS_URL, {"facility": str(world["a"].id)}).json()[0]
        assert scoped_row["facility"] == str(world["a"].id)
        assert api.get(STATEMENTS_URL).json()[0]["facility"] is None
        ranged = api.get(RANGE_URL, _range_params(world["b"])).json()
        assert ranged["facility"] == str(world["b"].id)
        assert api.get(RANGE_URL, _range_params()).json()["facility"] is None

    def test_unrestricted_operator_reads_any_facility(self, world):
        assert _only_row(world["free"], world["b"])["facility"] == world["b"].id


@pytest.mark.django_db
@pytest.mark.parametrize("plan", ["semilla", "profesional", "enterprise"])
def test_facility_figures_match_the_summary_of_that_facility(plan):
    """La fila guardada de una sede dice lo mismo que `/finance/summary/?facility=`
    para el mismo mes: es el mismo cálculo, con la sede entera a la vista."""
    world = _build_world(plan)
    for facility in (world["a"], world["b"]):
        row = _only_row(world["boss"], facility)
        summary = _api(world["boss"]).get(SUMMARY_URL, {"facility": str(facility.id)}).data

        assert row["period_start"] == summary["period_start"]
        assert row["period_end"] == summary["period_end"]
        pairs = {
            "revenue_total": summary["ingresos_mes"],
            "animal_sales": summary["ingresos_animales"],
            "animal_expenses": summary["gastos"]["animales"],
            "supply_expenses": summary["gastos"]["insumos"],
            "health_expenses": summary["gastos"]["salud"],
            "crop_expenses": summary["gastos"]["cultivos"],
            "production_costs": summary["gastos"]["produccion"],
            "expenses_total": summary["gastos"]["total"],
            "net_profit": summary["utilidad_estimada"],
            "inventory_value": summary["valor_inventario"],
            "livestock_value": summary["valor_hato"],
            "estimated_equity": summary["patrimonio_estimado"],
        }
        if plan != "semilla":
            pairs["tool_expenses"] = summary["gastos"]["herramientas"]
            pairs["tools_value"] = summary["valor_herramientas"]
        if plan == "enterprise":
            pairs["loss_total"] = summary["perdidas"]
        for field, expected in pairs.items():
            assert Decimal(row[field]) == Decimal(str(expected)), (plan, facility.name, field)
        assert Decimal(row["expenses_total"]) > 0
        assert {k: Decimal(v) for k, v in row["revenue_by_product"].items()} == {
            k: Decimal(str(v)) for k, v in summary["ingresos_detalle"].items()
        }


@pytest.mark.django_db
class TestFacilityParamValidation:
    """Una sede desconocida, de otro tenant o eliminada es un 400, nunca una lista
    vacía ni una fila guardada."""

    @pytest.fixture
    def bad_ids(self, world):
        other_tenant = Tenant.objects.create(name="Otra finca", plan="enterprise")
        foreign = Facility.objects.create(tenant=other_tenant, name="Sede ajena")
        deleted = Facility.objects.create(tenant=world["tenant"], name="Sede eliminada")
        delete_facility(deleted)
        return {
            "unknown": "00000000-0000-0000-0000-000000000000",
            "malformed": "no-es-un-uuid",
            "foreign": str(foreign.id),
            "deleted": str(deleted.id),
        }

    @pytest.mark.parametrize("kind", ["unknown", "malformed", "foreign", "deleted"])
    def test_list_detail_and_range_answer_400(self, world, bad_ids, kind):
        api = _api(world["boss"])
        row_id = _only_row(world["boss"], world["a"])["id"]
        before = FinancialStatement.objects.count()
        value = bad_ids[kind]

        answers = [
            api.get(STATEMENTS_URL, {"facility": value}),
            api.get(f"{STATEMENTS_URL}{row_id}/", {"facility": value}),
            api.get(RANGE_URL, {**_range_params(), "facility": value}),
        ]

        for resp in answers:
            assert resp.status_code == 400
            assert resp.data["detail"] == "Sede no encontrada."
        assert FinancialStatement.objects.count() == before

    def test_a_restricted_user_gets_the_same_400(self, world, bad_ids):
        api = _api(world["scoped"])
        for value in bad_ids.values():
            assert api.get(STATEMENTS_URL, {"facility": value}).status_code == 400
            assert api.get(RANGE_URL, {**_range_params(), "facility": value}).status_code == 400


@pytest.mark.django_db
class TestRestrictedUser:
    def test_list_of_a_permitted_facility(self, world):
        row = _only_row(world["scoped"], world["a"])
        assert row["facility"] == world["a"].id
        assert Decimal(row["revenue_total"]) == REVENUE_A

    def test_the_row_is_the_whole_facility_whoever_lists_it(self, world):
        """La fila la genera quien liste primero y la leen todos los que pueden ver
        la sede: es una sola y no depende de los permisos de quien la pidió."""
        mine = _only_row(world["scoped"], world["a"])
        theirs = _only_row(world["boss"], world["a"])
        skip = {"generated_at"}
        assert {k: v for k, v in mine.items() if k not in skip} == {
            k: v for k, v in theirs.items() if k not in skip
        }
        assert FinancialStatement.objects.for_tenant(world["tenant"]).count() == 1

    def test_list_of_another_facility_is_refused_and_writes_nothing(self, world):
        resp = _list(world["scoped"], world["b"])
        assert resp.status_code == 403
        assert resp.data["detail"] == STATEMENTS_FACILITY_NOT_PERMITTED
        assert "?facility=" in resp.data["detail"]
        assert FinancialStatement.objects.count() == 0

    def test_range_of_a_permitted_facility(self, world):
        resp = _api(world["scoped"]).get(RANGE_URL, _range_params(world["a"]))
        assert resp.status_code == 200
        assert resp.data["facility"] == world["a"].id
        assert Decimal(resp.data["revenue_total"]) == REVENUE_A
        admin = _api(world["boss"]).get(RANGE_URL, _range_params(world["a"]))
        assert resp.data["expenses_total"] == admin.data["expenses_total"]
        assert resp.data["net_profit"] == admin.data["net_profit"]

    def test_range_of_another_facility_is_refused(self, world):
        resp = _api(world["scoped"]).get(RANGE_URL, _range_params(world["b"]))
        assert resp.status_code == 403
        assert resp.data["detail"] == STATEMENTS_FACILITY_NOT_PERMITTED

    def test_detail_of_a_permitted_facility_row(self, world):
        row_id = _only_row(world["boss"], world["a"])["id"]
        api = _api(world["scoped"])
        for params in ({}, {"facility": str(world["a"].id)}):
            resp = api.get(f"{STATEMENTS_URL}{row_id}/", params)
            assert resp.status_code == 200, params
            assert resp.data["facility"] == world["a"].id

    def test_detail_of_another_facility_row_is_refused(self, world):
        b_row = _only_row(world["boss"], world["b"])["id"]
        api = _api(world["scoped"])

        by_id = api.get(f"{STATEMENTS_URL}{b_row}/")
        assert by_id.status_code == 403
        assert by_id.data["detail"] == STATEMENTS_SCOPED_USER_DENIED

        asking_b = api.get(f"{STATEMENTS_URL}{b_row}/", {"facility": str(world["b"].id)})
        assert asking_b.status_code == 403
        assert asking_b.data["detail"] == STATEMENTS_FACILITY_NOT_PERMITTED

        # Pedirla bajo su propia sede tampoco la entrega.
        under_mine = api.get(f"{STATEMENTS_URL}{b_row}/", {"facility": str(world["a"].id)})
        assert under_mine.status_code == 404

    def test_detail_does_not_tell_which_row_was_refused(self, world):
        """El consolidado, la fila de otra sede y un id que no existe responden
        lo mismo: el 403 de siempre para un usuario acotado."""
        consolidated = _only_row(world["boss"])["id"]
        b_row = _only_row(world["boss"], world["b"])["id"]
        api = _api(world["scoped"])
        answers = [
            api.get(f"{STATEMENTS_URL}{row_id}/")
            for row_id in (consolidated, b_row, "00000000-0000-0000-0000-000000000000")
        ]
        assert {resp.status_code for resp in answers} == {403}
        assert {resp.data["detail"] for resp in answers} == {STATEMENTS_SCOPED_USER_DENIED}

    def test_user_with_two_facilities_gets_each_one_separately(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["scoped"], facility=world["b"]
        )
        assert Decimal(_only_row(world["scoped"], world["a"])["revenue_total"]) == REVENUE_A
        assert Decimal(_only_row(world["scoped"], world["b"])["revenue_total"]) == REVENUE_B
        # Tener todas las sedes no le abre el consolidado, que incluye lo que no tiene sede.
        assert _list(world["scoped"]).status_code == 403


@pytest.mark.django_db
class TestRestrictedUserWithNoFacility:
    """`permitted_facility_ids` da un conjunto vacío: acotado y sin ninguna sede.
    No es "sin restricción": no recibe ningún histórico."""

    @pytest.fixture
    def nobody(self, world):
        UserFacilityPermission.objects.filter(user=world["scoped"]).delete()
        world["scoped"].refresh_from_db()
        assert world["scoped"].facility_access_restricted is True
        return world["scoped"]

    def test_every_history_is_refused(self, world, nobody):
        a_row = _only_row(world["boss"], world["a"])["id"]
        consolidated = _only_row(world["boss"])["id"]
        before = FinancialStatement.objects.count()
        api = _api(nobody)

        assert api.get(STATEMENTS_URL).data["detail"] == STATEMENTS_SCOPED_USER_DENIED
        assert api.get(RANGE_URL, _range_params()).status_code == 403
        for facility in (world["a"], world["b"]):
            listed = _list(nobody, facility)
            assert listed.status_code == 403
            assert listed.data["detail"] == STATEMENTS_FACILITY_NOT_PERMITTED
            assert api.get(RANGE_URL, _range_params(facility)).status_code == 403
        for row_id in (a_row, consolidated):
            assert api.get(f"{STATEMENTS_URL}{row_id}/").status_code == 403
        assert (
            api.get(f"{STATEMENTS_URL}{a_row}/", {"facility": str(world["a"].id)}).status_code
            == 403
        )
        assert FinancialStatement.objects.count() == before


@pytest.mark.django_db
class TestDetailNeverCrossesScopes:
    def test_unrestricted_user_reads_any_row_by_id(self, world):
        a_row = _only_row(world["boss"], world["a"])["id"]
        resp = _api(world["free"]).get(f"{STATEMENTS_URL}{a_row}/")
        assert resp.status_code == 200
        assert resp.data["facility"] == world["a"].id

    def test_a_row_is_not_served_under_another_facility(self, world):
        a_row = _only_row(world["boss"], world["a"])["id"]
        consolidated = _only_row(world["boss"])["id"]
        api = _api(world["boss"])
        other = {"facility": str(world["b"].id)}
        assert api.get(f"{STATEMENTS_URL}{a_row}/", other).status_code == 404
        assert api.get(f"{STATEMENTS_URL}{consolidated}/", other).status_code == 404

    def test_rows_of_another_tenant_are_not_found(self, world):
        other = _build_world("profesional")
        foreign_row = _only_row(other["boss"], other["a"])["id"]
        assert _api(world["boss"]).get(f"{STATEMENTS_URL}{foreign_row}/").status_code == 404

    def test_a_deleted_facility_keeps_its_rows_but_they_are_not_read(self, world):
        tenant, b = world["tenant"], world["b"]
        b_row = _only_row(world["boss"], b)["id"]
        # Una sede con registros se elimina con borrado suave: el PROTECT no corre.
        delete_facility(b)

        assert _list(world["boss"], b).status_code == 400
        assert _api(world["boss"]).get(f"{STATEMENTS_URL}{b_row}/").status_code == 404
        assert FinancialStatement.objects.for_tenant(tenant).filter(pk=b_row).exists()
        # El consolidado sigue contando los registros vigentes de esa sede.
        assert Decimal(_only_row(world["boss"])["revenue_total"]) == REVENUE_ALL


@pytest.mark.django_db
class TestRangeByFacility:
    def test_range_is_scoped_and_never_persisted(self, world):
        api = _api(world["boss"])
        for facility, revenue in ((world["a"], REVENUE_A), (world["b"], REVENUE_B)):
            resp = api.get(RANGE_URL, _range_params(facility))
            assert resp.status_code == 200
            assert resp.data["facility"] == facility.id
            assert resp.data["period_type"] == "personalizado"
            assert resp.data["equity_as_of"] == "today"
            assert Decimal(resp.data["revenue_total"]) == revenue
        assert FinancialStatement.objects.count() == 0

    def test_range_of_the_month_matches_the_persisted_facility_row(self, world):
        start, end = _month()
        row = _only_row(world["boss"], world["a"])
        if end > timezone.localdate():
            # El rango no admite fechas futuras: se compara hasta hoy, y todos los
            # registros del mundo de prueba son de hoy o anteriores.
            end = timezone.localdate()
        resp = _api(world["boss"]).get(
            RANGE_URL,
            {"start": start.isoformat(), "end": end.isoformat(), "facility": str(world["a"].id)},
        )
        for field in ("revenue_total", "expenses_total", "net_profit", "estimated_equity"):
            assert resp.data[field] == row[field], field

    def test_same_limits_as_the_consolidated_range(self, world):
        api = _api(world["boss"])
        today = timezone.localdate()
        facility = str(world["a"].id)

        future = api.get(
            RANGE_URL,
            {
                "start": today.isoformat(),
                "end": (today + timedelta(days=1)).isoformat(),
                "facility": facility,
            },
        )
        assert future.data["errors"]["end"] == ["La fecha final no puede ser futura."]

        too_long = api.get(
            RANGE_URL,
            {
                "start": (today - timedelta(days=366)).isoformat(),
                "end": today.isoformat(),
                "facility": facility,
            },
        )
        assert too_long.data["errors"]["end"] == ["El rango no puede pasar de 366 días."]

        widest = api.get(
            RANGE_URL,
            {
                "start": (today - timedelta(days=365)).isoformat(),
                "end": today.isoformat(),
                "facility": facility,
            },
        )
        assert widest.status_code == 200
        assert FinancialStatement.objects.count() == 0


def _statement(tenant, facility=None, **overrides):
    start, end = _month()
    data = dict(
        tenant=tenant,
        facility=facility,
        period_start=start,
        period_end=end,
        period_type=FinancialStatement.PeriodType.MENSUAL,
        plan_level=FinancialStatement.PlanLevel.SEMILLA,
    )
    data.update(overrides)
    return FinancialStatement.objects.create(**data)


@pytest.mark.django_db
class TestUniqueness:
    def test_one_consolidated_row_per_period(self, world):
        _statement(world["tenant"])
        with pytest.raises(IntegrityError), transaction.atomic():
            _statement(world["tenant"])

    def test_one_row_per_facility_and_period(self, world):
        _statement(world["tenant"], world["a"])
        with pytest.raises(IntegrityError), transaction.atomic():
            _statement(world["tenant"], world["a"])

    def test_the_consolidated_row_and_each_facility_share_a_period(self, world):
        _statement(world["tenant"])
        _statement(world["tenant"], world["a"])
        _statement(world["tenant"], world["b"])
        assert FinancialStatement.objects.for_tenant(world["tenant"]).count() == 3

    def test_another_period_or_type_is_another_row(self, world):
        start, _ = _month()
        last_end = start - timedelta(days=1)
        for facility in (None, world["a"]):
            _statement(world["tenant"], facility)
            _statement(
                world["tenant"],
                facility,
                period_start=last_end.replace(day=1),
                period_end=last_end,
            )
            _statement(
                world["tenant"], facility, period_type=FinancialStatement.PeriodType.TRIMESTRAL
            )
        assert FinancialStatement.objects.for_tenant(world["tenant"]).count() == 6

    def test_a_facility_with_history_cannot_be_hard_deleted(self, world):
        """PROTECT, como el resto de modelos con sede: el borrado real lo frena;
        el borrado suave (el único que hace la API) conserva el histórico."""
        from django.db.models import ProtectedError

        empty = Facility.objects.create(tenant=world["tenant"], name="Sede vacía")
        _statement(world["tenant"], empty)
        with pytest.raises(ProtectedError):
            empty.delete()


@pytest.mark.django_db
class TestPersistenceGuard:
    """`generate_statement(persist=True)` nunca guarda un histórico a nombre de un
    usuario que no lo puede ver, aunque quien llame se salte el permiso."""

    def test_a_restricted_user_never_persists_the_consolidated_row(self, world):
        start, end = _month()
        with pytest.raises(ValueError):
            generate_statement(
                world["tenant"], start, end, "enterprise", persist=True, user=world["scoped"]
            )
        assert FinancialStatement.objects.count() == 0

    def test_a_restricted_user_never_persists_another_facility(self, world):
        start, end = _month()
        with pytest.raises(ValueError):
            generate_statement(
                world["tenant"],
                start,
                end,
                "enterprise",
                persist=True,
                facility=world["b"],
                user=world["scoped"],
            )
        assert FinancialStatement.objects.count() == 0

    def test_a_permitted_facility_is_persisted_whole(self, world):
        start, end = _month()
        stmt = generate_statement(
            world["tenant"],
            start,
            end,
            "enterprise",
            persist=True,
            facility=world["a"],
            user=world["scoped"],
        )
        assert stmt.facility_id == world["a"].id
        assert stmt.revenue_total == REVENUE_A

    def test_an_on_demand_statement_is_still_cut_by_the_user(self, world):
        """Sin persistir, el recorte por permisos sigue igual que en el summary."""
        start, end = _month()
        stmt = generate_statement(
            world["tenant"], start, end, "enterprise", facility=world["b"], user=world["scoped"]
        )
        assert stmt.revenue_total == Decimal("0")
        assert stmt.pk is not None and not FinancialStatement.objects.filter(pk=stmt.pk).exists()
