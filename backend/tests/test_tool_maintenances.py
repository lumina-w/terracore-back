"""The maintenance history of the tools and how it feeds the tool expense."""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from finance.services import build_statement_data, tenant_plan_level
from inventory.models import Tool, ToolMaintenance

URL = "/api/v1/inventory/tool-maintenances/"
TOOLS_URL = "/api/v1/inventory/tools/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _user(plan="profesional", role=User.Role.ADMIN, email="a@farm.com"):
    tenant = Tenant.objects.create(name=f"Farm {email}", plan=plan)
    return tenant, User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=role
    )


def _tool(tenant, **kwargs):
    defaults = dict(
        name="Guadaña",
        code="HER-001",
        last_maintenance=date(2026, 1, 10),
        maintenance_cost=Decimal("50000"),
    )
    defaults.update(kwargs)
    return Tool.objects.create(tenant=tenant, **defaults)


@pytest.mark.django_db
class TestToolMaintenanceHistory:
    def test_a_new_tool_starts_its_history_with_its_last_maintenance(self):
        tenant, _ = _user()
        tool = _tool(tenant)
        rows = list(ToolMaintenance.objects.filter(tool=tool))
        assert [(r.date, r.cost) for r in rows] == [(date(2026, 1, 10), Decimal("50000"))]

    def test_registering_a_maintenance_keeps_the_previous_one(self):
        tenant, user = _user()
        tool = _tool(tenant)
        resp = _client(user).post(
            URL,
            {"tool": str(tool.pk), "date": "2026-03-01", "cost": "80000", "notes": "Afilado"},
            format="json",
        )
        assert resp.status_code == 201
        assert ToolMaintenance.objects.filter(tool=tool, deleted_at__isnull=True).count() == 2
        tool.refresh_from_db()
        assert tool.last_maintenance == date(2026, 3, 1)
        assert tool.maintenance_cost == Decimal("80000")

        listed = _client(user).get(URL, {"tool": str(tool.pk)}).data
        rows = listed["results"] if isinstance(listed, dict) else listed
        assert [r["date"] for r in rows] == ["2026-03-01", "2026-01-10"]

    def test_deleting_the_latest_one_moves_the_summary_back(self):
        tenant, user = _user()
        tool = _tool(tenant)
        latest = ToolMaintenance.objects.create(
            tenant=tenant, tool=tool, date=date(2026, 3, 1), cost=Decimal("80000")
        )
        assert _client(user).delete(f"{URL}{latest.pk}/").status_code == 204
        tool.refresh_from_db()
        assert tool.last_maintenance == date(2026, 1, 10)
        assert tool.maintenance_cost == Decimal("50000")

    def test_editing_the_tool_corrects_its_latest_maintenance(self):
        tenant, user = _user()
        tool = _tool(tenant)
        resp = _client(user).patch(
            f"{TOOLS_URL}{tool.pk}/", {"maintenance_cost": "60000"}, format="json"
        )
        assert resp.status_code == 200
        rows = ToolMaintenance.objects.filter(tool=tool, deleted_at__isnull=True)
        assert [r.cost for r in rows] == [Decimal("60000")]

    def test_every_maintenance_in_the_period_is_a_tool_expense(self):
        tenant, user = _user()
        tool = _tool(tenant, last_maintenance=date(2026, 3, 5), maintenance_cost=Decimal("10000"))
        ToolMaintenance.objects.create(
            tenant=tenant, tool=tool, date=date(2026, 3, 20), cost=Decimal("15000")
        )
        ToolMaintenance.objects.create(
            tenant=tenant, tool=tool, date=date(2026, 4, 2), cost=Decimal("99999")
        )
        data = build_statement_data(
            tenant, date(2026, 3, 1), date(2026, 3, 31), tenant_plan_level(tenant), user=user
        )
        assert data["tool_expenses"] == Decimal("25000")

    def test_a_future_date_is_refused(self):
        tenant, user = _user()
        tool = _tool(tenant)
        resp = _client(user).post(
            URL, {"tool": str(tool.pk), "date": "2999-01-01", "cost": "1"}, format="json"
        )
        assert resp.status_code == 400

    def test_another_tenants_tool_is_not_found(self):
        _, user = _user()
        other, _ = _user(email="b@farm.com")
        foreign = _tool(other)
        resp = _client(user).post(
            URL, {"tool": str(foreign.pk), "date": "2026-01-01", "cost": "1"}, format="json"
        )
        assert resp.status_code == 400

    def test_semilla_has_no_history(self):
        _, user = _user(plan="semilla")
        assert _client(user).get(URL).status_code == 403

    def test_an_operator_records_but_cannot_delete(self):
        tenant, user = _user(role=User.Role.OPERATOR)
        tool = _tool(tenant)
        resp = _client(user).post(
            URL, {"tool": str(tool.pk), "date": "2026-02-01", "cost": "1"}, format="json"
        )
        assert resp.status_code == 201
        assert _client(user).delete(f"{URL}{resp.data['id']}/").status_code == 403


@pytest.mark.django_db
class TestEnterpriseCostStructure:
    def test_fixed_and_variable_split_the_expenses(self):
        from finance.models import Expense, LossRecord

        tenant, user = _user(plan="enterprise")
        _tool(tenant, last_maintenance=date(2026, 3, 5), maintenance_cost=Decimal("10000"))
        for category, amount in (("salario", 300), ("general", 50), ("transporte", 40)):
            Expense.objects.create(
                tenant=tenant,
                category=category,
                description=category,
                date=date(2026, 3, 10),
                amount=Decimal(amount),
            )
        LossRecord.objects.create(
            tenant=tenant, cause="otro", estimated_value=Decimal("7"), occurred_at=date(2026, 3, 11)
        )

        data = build_statement_data(
            tenant, date(2026, 3, 1), date(2026, 3, 31), tenant_plan_level(tenant), user=user
        )

        assert data["fixed_costs"] == Decimal("10350")
        assert data["variable_costs"] == Decimal("40")
        assert data["expenses_total"] == Decimal("10397")
        # Compared as amounts: Postgres keeps the column scale ("10000.00"), SQLite does not.
        assert {k: Decimal(v) for k, v in data["cost_structure"].items()} == {
            "salarios": Decimal("300"),
            "gastos_generales": Decimal("50"),
            "mantenimiento_herramientas": Decimal("10000"),
        }

    def test_profesional_keeps_them_at_zero(self):
        tenant, user = _user()
        data = build_statement_data(
            tenant, date(2026, 3, 1), date(2026, 3, 31), tenant_plan_level(tenant), user=user
        )
        assert data["fixed_costs"] == 0 and data["variable_costs"] == 0


DETAIL_URL = "/api/v1/finance/summary/detail/"


@pytest.mark.django_db
class TestSummaryDetailForToolsAndLosses:
    def test_tool_expense_opens_each_maintenance_of_the_month(self):
        tenant, user = _user()
        tool = _tool(tenant, last_maintenance=date(2026, 3, 5), maintenance_cost=Decimal("10000"))
        ToolMaintenance.objects.create(
            tenant=tenant, tool=tool, date=date(2026, 2, 1), cost=Decimal("1")
        )
        resp = _client(user).get(
            DETAIL_URL, {"figure": "herramientas", "start": "2026-03-01", "end": "2026-03-31"}
        )
        assert resp.status_code == 200
        assert resp.data["count"] == 1
        row = resp.data["results"][0] if "results" in resp.data else resp.data["rows"][0]
        assert row["model"] == "tool" and row["id"] == str(tool.pk)
        assert resp.data["total"] == 10000

    def test_losses_open_their_records_on_enterprise(self):
        from finance.models import LossRecord

        tenant, user = _user(plan="enterprise")
        LossRecord.objects.create(
            tenant=tenant, cause="otro", estimated_value=Decimal("7"), occurred_at=date(2026, 3, 11)
        )
        resp = _client(user).get(
            DETAIL_URL, {"figure": "perdidas", "start": "2026-03-01", "end": "2026-03-31"}
        )
        assert resp.status_code == 200
        assert resp.data["total"] == 7

    def test_losses_are_refused_on_semilla(self):
        _, user = _user(plan="semilla")
        assert _client(user).get(DETAIL_URL, {"figure": "perdidas"}).status_code == 403

    def test_tools_are_refused_on_semilla(self):
        _, user = _user(plan="semilla")
        assert _client(user).get(DETAIL_URL, {"figure": "herramientas"}).status_code == 403
