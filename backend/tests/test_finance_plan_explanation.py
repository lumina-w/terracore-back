"""Resumen financiero por plan: herramientas solo desde Profesional y `calculo`."""

from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Tool

SUMMARY_URL = "/api/v1/finance/summary/"
STATEMENTS_URL = "/api/v1/finance/statements/"


def _admin(plan):
    tenant = Tenant.objects.create(name=f"F-{plan}", plan=plan)
    user = User.objects.create_user(
        email=f"a@{plan}.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    Tool.objects.create(
        tenant=tenant,
        code="H1",
        name="Guadaña",
        condition="bueno",
        purchase_cost=Decimal("500000"),
    )
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.mark.django_db
class TestSummaryByPlan:
    def test_semilla_has_no_tools_value(self):
        data = _admin("semilla").get(SUMMARY_URL).data
        assert data["herramientas_aplica"] is False
        assert data["valor_herramientas"] == 0.0
        assert data["patrimonio_estimado"] == 0.0
        assert "valor_herramientas" not in data["calculo"]
        assert "gastos.herramientas" not in data["calculo"]
        assert "Comprarlos no es un gasto" in data["calculo"]["gastos.insumos"]["formula"]

    def test_profesional_counts_tools(self):
        data = _admin("profesional").get(SUMMARY_URL).data
        assert data["herramientas_aplica"] is True
        assert data["valor_herramientas"] == 500000.0
        assert data["patrimonio_estimado"] == 500000.0
        assert "valor_herramientas" in data["calculo"]
        assert "gastos.insumos" in data["calculo"]
        assert "perdidas" in data["calculo"]
        assert "perdidas" in data
        assert "costos_fijos" not in data["calculo"] and "costos_fijos" not in data

    def test_enterprise_explains_everything(self):
        data = _admin("enterprise").get(SUMMARY_URL).data
        assert {"perdidas", "costos_fijos", "ingresos_mes", "patrimonio_estimado"} <= set(
            data["calculo"]
        )
        assert data["calculo"]["ingresos_mes"]["formula"]

    def test_semilla_statements_omit_tools(self):
        resp = _admin("semilla").get(STATEMENTS_URL)
        row = (resp.data["results"] if isinstance(resp.data, dict) else resp.data)[0]
        assert row["tools_applicable"] is False
        assert "tools_value" not in row

    def test_profesional_statements_keep_tools(self):
        resp = _admin("profesional").get(STATEMENTS_URL)
        row = (resp.data["results"] if isinstance(resp.data, dict) else resp.data)[0]
        assert row["tools_applicable"] is True
        assert Decimal(str(row["tools_value"])) == Decimal("500000")
