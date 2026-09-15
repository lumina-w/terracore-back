"""Tests: BulkDeleteAnimalView, SupplyViewSet.bulk_delete, ProductionBatchViewSet.bulk_delete use soft_delete."""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from inventory.models import Supply
from production.models import ProductionBatch

ANIMALS_BULK_URL = "/api/v1/animals/bulk-delete/"
SUPPLIES_BULK_URL = "/api/v1/inventory/supplies/bulk-delete/"
BATCHES_BULK_URL = "/api/v1/production/batches/bulk-delete/"
ANIMALS_URL = "/api/v1/animals/"
SUPPLIES_URL = "/api/v1/inventory/supplies/"
BATCHES_URL = "/api/v1/production/batches/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="BulkFarm")
    user = User.objects.create_user(
        email="admin@bulkfarm.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        plan=User.Plan.PROFESIONAL,
    )
    return tenant, user


def _animal(tenant, code):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("400.00"),
        health_status="sano",
        location="Potrero 1",
        purchase_price=Decimal("1000000"),
    )


def _supply(tenant, name="Pasto"):
    return Supply.objects.create(
        tenant=tenant,
        name=name,
        category="alimento",
        quantity=Decimal("50.00"),
        unit="kg",
    )


def _batch(tenant, code_suffix="1"):
    return ProductionBatch.objects.create(
        tenant=tenant,
        date=date(2026, 1, 1),
        product_type="leche",
        quantity=Decimal("100.00"),
        unit="L",
    )


# ── Animal bulk delete ────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_bulk_delete_animals_soft_deletes(farm):
    tenant, user = farm
    a1 = _animal(tenant, "A01")
    a2 = _animal(tenant, "A02")

    resp = _client(user).post(ANIMALS_BULK_URL, {"ids": [str(a1.pk), str(a2.pk)]}, format="json")

    assert resp.status_code == 200
    data = resp.json()
    assert data["deleted_count"] == 2

    a1.refresh_from_db()
    a2.refresh_from_db()
    assert a1.deleted_at is not None
    assert a2.deleted_at is not None

    list_resp = _client(user).get(ANIMALS_URL)
    ids = [a["id"] for a in list_resp.json()]
    assert str(a1.pk) not in ids
    assert str(a2.pk) not in ids


@pytest.mark.django_db
def test_bulk_delete_animals_already_deleted_returns_error(farm):
    tenant, user = farm
    a = _animal(tenant, "A03")
    a.soft_delete()

    resp = _client(user).post(ANIMALS_BULK_URL, {"ids": [str(a.pk)]}, format="json")

    assert resp.status_code == 400


@pytest.mark.django_db
def test_bulk_delete_animals_increments_version(farm):
    tenant, user = farm
    a = _animal(tenant, "A04")
    original_version = a.version

    _client(user).post(ANIMALS_BULK_URL, {"ids": [str(a.pk)]}, format="json")

    a.refresh_from_db()
    assert a.version == original_version + 1


# ── Supply bulk delete ────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_bulk_delete_supplies_soft_deletes(farm):
    tenant, user = farm
    s1 = _supply(tenant, "Pasto A")
    s2 = _supply(tenant, "Pasto B")

    resp = _client(user).post(SUPPLIES_BULK_URL, {"ids": [str(s1.pk), str(s2.pk)]}, format="json")

    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 2

    s1.refresh_from_db()
    s2.refresh_from_db()
    assert s1.deleted_at is not None
    assert s2.deleted_at is not None

    list_resp = _client(user).get(SUPPLIES_URL)
    ids = [s["id"] for s in list_resp.json()]
    assert str(s1.pk) not in ids
    assert str(s2.pk) not in ids


@pytest.mark.django_db
def test_bulk_delete_supplies_already_deleted_returns_error(farm):
    tenant, user = farm
    s = _supply(tenant, "Pasto C")
    s.soft_delete()

    resp = _client(user).post(SUPPLIES_BULK_URL, {"ids": [str(s.pk)]}, format="json")

    assert resp.status_code == 400


# ── ProductionBatch bulk delete ───────────────────────────────────────────────


@pytest.mark.django_db
def test_bulk_delete_batches_soft_deletes(farm):
    tenant, user = farm
    b1 = _batch(tenant)
    b2 = _batch(tenant)

    resp = _client(user).post(BATCHES_BULK_URL, {"ids": [str(b1.pk), str(b2.pk)]}, format="json")

    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 2

    b1.refresh_from_db()
    b2.refresh_from_db()
    assert b1.deleted_at is not None
    assert b2.deleted_at is not None

    list_resp = _client(user).get(BATCHES_URL)
    ids = [b["id"] for b in list_resp.json()]
    assert str(b1.pk) not in ids
    assert str(b2.pk) not in ids


@pytest.mark.django_db
def test_bulk_delete_batches_already_deleted_returns_error(farm):
    tenant, user = farm
    b = _batch(tenant)
    b.soft_delete()

    resp = _client(user).post(BATCHES_BULK_URL, {"ids": [str(b.pk)]}, format="json")

    assert resp.status_code == 400
