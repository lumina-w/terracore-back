"""From Profesional a supply's supplier must be one of Finanzas' active suppliers."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from finance.models import Supplier
from inventory.models import Supply
from inventory.serializers import UNKNOWN_SUPPLIER_MSG

SUPPLIES_URL = "/api/v1/inventory/supplies/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _admin(plan):
    tenant = Tenant.objects.create(name=f"Farm {plan}", plan=plan)
    user = User.objects.create_user(
        email=f"admin-{plan}@farm.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    return tenant, user


def _payload(**kwargs):
    data = {
        "name": "Concentrado",
        "category": "alimento",
        "quantity": "10",
        "min_quantity": "1",
        "unit": "kg",
        "unit_cost": "0",
    }
    data.update(kwargs)
    return data


@pytest.mark.django_db
class TestSupplierCatalogRule:
    def test_profesional_refuses_a_supplier_outside_the_catalog(self):
        _, user = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(user).post(SUPPLIES_URL, _payload(supplier="Desconocido"), format="json")
        assert resp.status_code == 400
        assert resp.data["errors"]["supplier"] == [UNKNOWN_SUPPLIER_MSG]

    def test_profesional_accepts_an_active_supplier_ignoring_case_and_accents(self):
        tenant, user = _admin(Tenant.Plan.PROFESIONAL)
        Supplier.objects.create(tenant=tenant, name="Agroveterinaria Urabá")
        resp = _client(user).post(
            SUPPLIES_URL, _payload(supplier="agroveterinaria uraba"), format="json"
        )
        assert resp.status_code == 201

    def test_enterprise_refuses_an_inactive_supplier(self):
        tenant, user = _admin(Tenant.Plan.ENTERPRISE)
        Supplier.objects.create(tenant=tenant, name="Solla", is_active=False)
        resp = _client(user).post(SUPPLIES_URL, _payload(supplier="Solla"), format="json")
        assert resp.status_code == 400

    def test_semilla_keeps_free_text(self):
        _, user = _admin(Tenant.Plan.SEMILLA)
        resp = _client(user).post(SUPPLIES_URL, _payload(supplier="Cualquiera"), format="json")
        assert resp.status_code == 201

    def test_an_unchanged_legacy_supplier_can_still_be_edited(self):
        tenant, user = _admin(Tenant.Plan.PROFESIONAL)
        supply = Supply.objects.create(
            tenant=tenant,
            name="Sal",
            category="alimento",
            quantity=1,
            min_quantity=0,
            unit="kg",
            supplier="Antiguo",
        )
        resp = _client(user).patch(
            f"{SUPPLIES_URL}{supply.pk}/", {"supplier": "Antiguo", "nota": "x"}, format="json"
        )
        assert resp.status_code == 200

    def test_import_reports_the_unknown_supplier(self):
        _, user = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(user).post(
            f"{SUPPLIES_URL}import/",
            {"records": [_payload(supplier="Desconocido")]},
            format="json",
        )
        assert resp.status_code == 400
        assert resp.data["errors"][0]["detail"] == UNKNOWN_SUPPLIER_MSG


SUPPLIERS_URL = "/api/v1/finance/suppliers/"


@pytest.mark.django_db
class TestSupplierNit:
    def test_a_wrong_check_digit_is_refused(self):
        _, user = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(user).post(
            SUPPLIERS_URL, {"name": "Solla", "nit": "900000000-1"}, format="json"
        )
        assert resp.status_code == 400
        assert "nit" in resp.data["errors"]

    def test_a_valid_nit_is_stored_without_dots(self):
        _, user = _admin(Tenant.Plan.PROFESIONAL)
        resp = _client(user).post(
            SUPPLIERS_URL, {"name": "Solla", "nit": "900.000.000-5"}, format="json"
        )
        assert resp.status_code == 201
        assert resp.data["nit"] == "900000000-5"

    def test_an_old_nit_without_check_digit_survives_an_edit(self):
        tenant, user = _admin(Tenant.Plan.PROFESIONAL)
        supplier = Supplier.objects.create(tenant=tenant, name="Viejo", nit="12345")
        resp = _client(user).patch(
            f"{SUPPLIERS_URL}{supplier.pk}/", {"nit": "12345", "notes": "x"}, format="json"
        )
        assert resp.status_code == 200
