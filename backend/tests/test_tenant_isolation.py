"""Tenant isolation: each module's list/detail/unauth cases."""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _admin(tenant, email):
    if tenant.plan != "profesional":
        tenant.plan = "profesional"
        tenant.save(update_fields=["plan"])
    return User.objects.create_user(
        email=email,
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        plan=User.Plan.PROFESIONAL,
    )


# ── Animals ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAnimalIsolation:
    def test_list_returns_only_own_tenant(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-ani@a.com")
        _make_animal(ta, "A1", "Alpha")
        _make_animal(tb, "B1", "Beta")
        resp = _client(ua).get("/api/v1/animals/")
        assert resp.status_code == 200
        codes = [r["code"] for r in resp.data]
        assert codes == ["A1"]

    def test_detail_other_tenant_returns_404(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-ani2@a.com")
        animal_b = _make_animal(tb, "B2", "Beta2")
        resp = _client(ua).get(f"/api/v1/animals/{animal_b.pk}/")
        assert resp.status_code == 404

    def test_unauthenticated_returns_401(self):
        resp = APIClient().get("/api/v1/animals/")
        assert resp.status_code == 401


def _make_animal(tenant, code, name, **kwargs):
    defaults = {
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": date(2020, 1, 15),
        "weight_kg": Decimal("500.00"),
        "location": "establo_norte",
        "purchase_price": Decimal("2000000.00"),
    }
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, code=code, name=name, **defaults)


# ── Supplies ─────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSupplyIsolation:
    def _supply(self, tenant, name):
        return Supply.objects.create(
            tenant=tenant, name=name, category="alimento", quantity=10, unit="kg"
        )

    def test_list_returns_only_own_tenant(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-sup@a.com")
        self._supply(ta, "SupA")
        self._supply(tb, "SupB")
        resp = _client(ua).get("/api/v1/inventory/supplies/")
        assert resp.status_code == 200
        names = [r["name"] for r in resp.data]
        assert names == ["SupA"]

    def test_detail_other_tenant_returns_404(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-sup2@a.com")
        sup_b = self._supply(tb, "SupB2")
        resp = _client(ua).get(f"/api/v1/inventory/supplies/{sup_b.pk}/")
        assert resp.status_code == 404

    def test_unauthenticated_returns_401(self):
        resp = APIClient().get("/api/v1/inventory/supplies/")
        assert resp.status_code == 401


# ── Tools ─────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestToolIsolation:
    def test_list_returns_only_own_tenant(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-tool@a.com")
        Tool.objects.create(tenant=ta, name="ToolA")
        Tool.objects.create(tenant=tb, name="ToolB")
        resp = _client(ua).get("/api/v1/inventory/tools/")
        assert resp.status_code == 200
        names = [r["name"] for r in resp.data]
        assert names == ["ToolA"]

    def test_detail_other_tenant_returns_404(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-tool2@a.com")
        tool_b = Tool.objects.create(tenant=tb, name="ToolB2")
        resp = _client(ua).get(f"/api/v1/inventory/tools/{tool_b.pk}/")
        assert resp.status_code == 404

    def test_unauthenticated_returns_401(self):
        resp = APIClient().get("/api/v1/inventory/tools/")
        assert resp.status_code == 401


# ── Production batches ────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestProductionBatchIsolation:
    def _batch(self, tenant, code):
        return ProductionBatch.objects.create(
            tenant=tenant,
            batch_code=code,
            date=date.today(),
            product_type="leche",
            quantity=100,
            unit="L",
        )

    def test_list_returns_only_own_tenant(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-prod@a.com")
        self._batch(ta, "BATCH-A")
        self._batch(tb, "BATCH-B")
        resp = _client(ua).get("/api/v1/production/batches/")
        assert resp.status_code == 200
        codes = [r["batch_code"] for r in resp.data]
        assert codes == ["BATCH-A"]

    def test_detail_other_tenant_returns_404(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-prod2@a.com")
        batch_b = self._batch(tb, "BATCH-B2")
        resp = _client(ua).get(f"/api/v1/production/batches/{batch_b.pk}/")
        assert resp.status_code == 404

    def test_unauthenticated_returns_401(self):
        resp = APIClient().get("/api/v1/production/batches/")
        assert resp.status_code == 401


# ── Vaccines ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestVaccineIsolation:
    def _animal(self, tenant, code):
        return _make_animal(tenant, code, code)

    def _vaccine(self, tenant, animal, name):
        return VaccineRecord.objects.create(
            tenant=tenant,
            animal=animal,
            vaccine_name=name,
            applied_at=date.today(),
            expires_at=date.today(),
        )

    def test_list_returns_only_own_tenant(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-vac@a.com")
        self._vaccine(ta, self._animal(ta, "VA1"), "VacA")
        self._vaccine(tb, self._animal(tb, "VB1"), "VacB")
        resp = _client(ua).get("/api/v1/health/vaccines/")
        assert resp.status_code == 200
        names = [r["vaccine_name"] for r in resp.data]
        assert names == ["VacA"]

    def test_detail_other_tenant_returns_404(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua-vac2@a.com")
        vac_b = self._vaccine(tb, self._animal(tb, "VB2"), "VacB2")
        resp = _client(ua).get(f"/api/v1/health/vaccines/{vac_b.pk}/")
        assert resp.status_code == 404

    def test_unauthenticated_returns_401(self):
        resp = APIClient().get("/api/v1/health/vaccines/")
        assert resp.status_code == 401
