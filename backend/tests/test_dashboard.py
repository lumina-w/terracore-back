"""Dashboard metrics: structure, data accuracy per metric, tenant isolation."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from animals.models import Animal
from core.models import Tenant
from health.models import VaccineRecord
from inventory.models import Supply
from production.models import ProductionBatch

DASHBOARD_URL = "/api/v1/dashboard/"
EXPECTED_KEYS = {
    "animals_active",
    "animals_this_month",
    "supplies_low_stock",
    "vaccines_expired",
    "vaccines_due_soon",
    "production_this_month",
    "production_last_month",
}


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmA")
    user = User.objects.create_user(
        email="admin@farma.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


@pytest.fixture
def other_tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmB")
    user = User.objects.create_user(
        email="admin@farmb.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _animal(tenant, code, health_status=Animal.HealthStatus.SANO):
    from datetime import date
    from decimal import Decimal

    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("500.00"),
        location="establo_norte",
        purchase_price=Decimal("2000000.00"),
        health_status=health_status,
    )


def _supply(tenant, name, quantity, min_quantity):
    return Supply.objects.create(
        tenant=tenant,
        name=name,
        category="alimento",
        quantity=quantity,
        min_quantity=min_quantity,
        unit="kg",
    )


def _vaccine(tenant, animal, expires_at, result=None):
    today = timezone.localdate()
    extra = {} if result is None else {"result": result}
    return VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name="VacTest",
        applied_at=today,
        expires_at=expires_at,
        **extra,
    )


def _batch(tenant, product_type, date, quantity):
    return ProductionBatch.objects.create(
        tenant=tenant,
        product_type=product_type,
        date=date,
        quantity=quantity,
        unit="L",
    )


# ── Structure ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestDashboardStructure:
    def test_authenticated_returns_200_with_expected_keys(self, auth_client, users):
        adm, _, _ = users
        resp = auth_client(adm).get(DASHBOARD_URL)
        assert resp.status_code == 200
        assert EXPECTED_KEYS.issubset(resp.data.keys())

    def test_unauthenticated_returns_401(self):
        assert APIClient().get(DASHBOARD_URL).status_code == 401

    def test_empty_tenant_returns_zeros(self, tenant_admin, auth_client):
        _, user = tenant_admin
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.status_code == 200
        assert resp.data["animals_active"] == 0
        assert resp.data["supplies_low_stock"] == 0
        assert resp.data["vaccines_expired"] == 0
        assert resp.data["vaccines_due_soon"] == 0
        assert resp.data["production_this_month"] == {}
        assert resp.data["production_last_month"] == {}


# ── animals_active ─────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAnimalsActive:
    def test_counts_non_fallecido_animals(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _animal(tenant, "A1", Animal.HealthStatus.SANO)
        _animal(tenant, "A2", Animal.HealthStatus.ENFERMO)
        _animal(tenant, "A3", Animal.HealthStatus.EN_TRATAMIENTO)
        _animal(tenant, "A4", Animal.HealthStatus.FALLECIDO)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["animals_active"] == 3

    def test_excludes_fallecido(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _animal(tenant, "A1", Animal.HealthStatus.FALLECIDO)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["animals_active"] == 0

    def test_all_statuses_except_fallecido_counted(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        for i, status in enumerate(
            [
                Animal.HealthStatus.SANO,
                Animal.HealthStatus.ENFERMO,
                Animal.HealthStatus.EN_TRATAMIENTO,
                Animal.HealthStatus.CUARENTENA,
            ]
        ):
            _animal(tenant, f"A{i}", status)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["animals_active"] == 4


# ── animals_this_month ─────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAnimalsThisMonth:
    def test_counts_animals_created_this_month(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _animal(tenant, "A1")
        _animal(tenant, "A2")
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["animals_this_month"] == 2

    def test_excludes_animals_created_last_month(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        today = timezone.localdate()
        last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        Animal.objects.filter(pk=animal.pk).update(
            created_at=timezone.make_aware(timezone.datetime(last_month.year, last_month.month, 1))
        )
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["animals_this_month"] == 0


# ── supplies_low_stock ─────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSuppliesLowStock:
    def test_counts_supplies_below_min(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _supply(tenant, "Pasto", quantity=5, min_quantity=10)
        _supply(tenant, "Heno", quantity=3, min_quantity=20)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["supplies_low_stock"] == 2

    def test_excludes_supply_at_min_quantity(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _supply(tenant, "Pasto", quantity=10, min_quantity=10)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["supplies_low_stock"] == 0

    def test_excludes_supply_above_min(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _supply(tenant, "Pasto", quantity=50, min_quantity=10)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["supplies_low_stock"] == 0

    def test_mixed_low_and_ok(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _supply(tenant, "S1", quantity=1, min_quantity=10)  # low
        _supply(tenant, "S2", quantity=10, min_quantity=10)  # ok
        _supply(tenant, "S3", quantity=20, min_quantity=10)  # ok
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["supplies_low_stock"] == 1


# ── vaccines_expired ───────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestVaccinesExpired:
    def test_counts_expired_vaccines(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        today = timezone.localdate()
        _vaccine(tenant, animal, today - timedelta(days=1))
        _vaccine(tenant, animal, today - timedelta(days=30))
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 2

    def test_excludes_expiring_today(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        _vaccine(tenant, animal, timezone.localdate())
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 0

    def test_excludes_future_vaccines(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        _vaccine(tenant, animal, timezone.localdate() + timedelta(days=10))
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 0

    def test_a_successful_dose_with_the_next_dose_passed_is_expired(
        self, tenant_admin, auth_client
    ):
        """`result` ya no decide: una próxima dosis pasada y sin aplicar es vencida."""
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        past = timezone.localdate() - timedelta(days=5)
        _vaccine(tenant, animal, past, result=VaccineRecord.Result.EXITOSO)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 1

    def test_an_applied_next_dose_is_ignored(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        past = timezone.localdate() - timedelta(days=5)
        record = _vaccine(tenant, animal, past, result=VaccineRecord.Result.EXITOSO)
        VaccineRecord.objects.filter(pk=record.pk).update(next_dose_applied=True)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 0

    def test_counts_expired_vaccines_whatever_the_result(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        past = timezone.localdate() - timedelta(days=5)
        _vaccine(tenant, animal, past, result=VaccineRecord.Result.PENDIENTE)
        _vaccine(tenant, animal, past, result=VaccineRecord.Result.REACCION)
        _vaccine(tenant, animal, past, result=VaccineRecord.Result.EXITOSO)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 3

    def test_ignores_soft_deleted_vaccines(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        _vaccine(tenant, animal, timezone.localdate() - timedelta(days=5)).soft_delete()
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 0


# ── vaccines_due_soon ──────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestVaccinesDueSoon:
    def test_counts_expiring_today(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        _vaccine(tenant, animal, timezone.localdate())
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_due_soon"] == 1

    def test_counts_expiring_within_30_days(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        today = timezone.localdate()
        _vaccine(tenant, animal, today + timedelta(days=15))
        _vaccine(tenant, animal, today + timedelta(days=30))
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_due_soon"] == 2

    def test_excludes_expired_vaccines(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        _vaccine(tenant, animal, timezone.localdate() - timedelta(days=1))
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_due_soon"] == 0

    def test_excludes_vaccines_beyond_30_days(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        _vaccine(tenant, animal, timezone.localdate() + timedelta(days=31))
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_due_soon"] == 0

    def test_counts_due_soon_whatever_the_result(self, tenant_admin, auth_client):
        """Misma regla que `?due_soon=true` del listado: `result` no decide."""
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        soon = timezone.localdate() + timedelta(days=10)
        _vaccine(tenant, animal, soon, result=VaccineRecord.Result.EXITOSO)
        _vaccine(tenant, animal, soon, result=VaccineRecord.Result.PENDIENTE)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["vaccines_due_soon"] == 2


# ── El panel y el listado de vacunas cuentan lo mismo ──────────────────────────


@pytest.mark.django_db
class TestVaccineMetricsMatchTheListFilters:
    def test_dashboard_counts_equal_the_rows_of_the_list_filters(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        animal = _animal(tenant, "A1")
        today = timezone.localdate()
        exitoso = VaccineRecord.Result.EXITOSO
        reaccion = VaccineRecord.Result.REACCION
        for days, result in (
            (-40, None),
            (-10, exitoso),
            (-1, reaccion),
            (0, exitoso),
            (5, None),
            (30, exitoso),
            (30, reaccion),
            (31, None),
        ):
            _vaccine(tenant, animal, today + timedelta(days=days), result=result)

        client = auth_client(user)
        metrics = client.get(DASHBOARD_URL).data
        expired = client.get("/api/v1/health/vaccines/", {"expired": "true"}).data
        due_soon = client.get("/api/v1/health/vaccines/", {"due_soon": "true"}).data

        assert metrics["vaccines_expired"] == len(expired) == 3
        assert metrics["vaccines_due_soon"] == len(due_soon) == 4


# ── production_this_month / production_last_month ──────────────────────────────


@pytest.mark.django_db
class TestProductionMetrics:
    def test_this_month_sums_by_type(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        today = timezone.localdate()
        _batch(tenant, "leche", today, 100)
        _batch(tenant, "leche", today, 50)
        _batch(tenant, "carne", today, 200)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["production_this_month"]["leche"] == 150.0
        assert resp.data["production_this_month"]["carne"] == 200.0

    def test_last_month_sums_by_type(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        today = timezone.localdate()
        last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        _batch(tenant, "huevo", last_month, 300)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["production_last_month"]["huevo"] == 300.0

    def test_this_month_excludes_last_month_batches(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        today = timezone.localdate()
        last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        _batch(tenant, "leche", last_month, 500)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert "leche" not in resp.data["production_this_month"]

    def test_last_month_excludes_this_month_batches(self, tenant_admin, auth_client):
        tenant, user = tenant_admin
        _batch(tenant, "leche", timezone.localdate(), 500)
        resp = auth_client(user).get(DASHBOARD_URL)
        assert "leche" not in resp.data["production_last_month"]

    def test_empty_month_returns_empty_dict(self, tenant_admin, auth_client):
        _, user = tenant_admin
        resp = auth_client(user).get(DASHBOARD_URL)
        assert resp.data["production_this_month"] == {}
        assert resp.data["production_last_month"] == {}


# ── Tenant isolation ───────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestTenantIsolation:
    def test_metrics_exclude_other_tenant_animals(
        self, tenant_admin, other_tenant_admin, auth_client
    ):
        tenant_a, user_a = tenant_admin
        tenant_b, _ = other_tenant_admin
        _animal(tenant_b, "B1")
        _animal(tenant_b, "B2")
        resp = auth_client(user_a).get(DASHBOARD_URL)
        assert resp.data["animals_active"] == 0

    def test_metrics_exclude_other_tenant_supplies(
        self, tenant_admin, other_tenant_admin, auth_client
    ):
        tenant_a, user_a = tenant_admin
        tenant_b, _ = other_tenant_admin
        _supply(tenant_b, "Pasto", quantity=1, min_quantity=10)
        resp = auth_client(user_a).get(DASHBOARD_URL)
        assert resp.data["supplies_low_stock"] == 0

    def test_metrics_exclude_other_tenant_vaccines(
        self, tenant_admin, other_tenant_admin, auth_client
    ):
        tenant_a, user_a = tenant_admin
        tenant_b, _ = other_tenant_admin
        animal_b = _animal(tenant_b, "B1")
        _vaccine(tenant_b, animal_b, timezone.localdate() - timedelta(days=1))
        resp = auth_client(user_a).get(DASHBOARD_URL)
        assert resp.data["vaccines_expired"] == 0

    def test_metrics_exclude_other_tenant_production(
        self, tenant_admin, other_tenant_admin, auth_client
    ):
        tenant_a, user_a = tenant_admin
        tenant_b, _ = other_tenant_admin
        _batch(tenant_b, "leche", timezone.localdate(), 999)
        resp = auth_client(user_a).get(DASHBOARD_URL)
        assert "leche" not in resp.data["production_this_month"]
