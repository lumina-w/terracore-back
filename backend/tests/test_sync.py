"""Tests for GET+POST /api/v1/sync/"""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant

SYNC_URL = "/api/v1/sync/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="SyncFarm")
    user = User.objects.create_user(
        email="admin@syncfarm.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        plan=User.Plan.PROFESIONAL,
    )
    return tenant, user


def _make_animal(tenant, **kwargs):
    defaults = dict(
        code=str(uuid.uuid4())[:8],
        name="Vaca Test",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        health_status="sano",
        location="Potrero 1",
        purchase_price=Decimal("1500000"),
    )
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, **defaults)


@pytest.mark.django_db
def test_pull_sin_last_sync(tenant_admin):
    tenant, user = tenant_admin
    _make_animal(tenant, code="A001", name="Animal 1")
    _make_animal(tenant, code="A002", name="Animal 2")

    resp = _client(user).get(SYNC_URL)

    assert resp.status_code == 200
    data = resp.json()
    assert "server_timestamp" in data
    assert "animals" in data
    assert "supplies" in data
    assert "tools" in data
    assert "production_batches" in data
    assert "vaccine_records" in data
    assert len(data["animals"]) == 2


@pytest.mark.django_db
def test_pull_con_last_sync(tenant_admin):
    tenant, user = tenant_admin
    a1 = _make_animal(tenant, code="OLD1", name="Old Animal")

    past = timezone.now() - timedelta(hours=1)
    Animal.objects.filter(pk=a1.pk).update(updated_at=past)

    a2 = _make_animal(tenant, code="NEW1", name="New Animal")

    last_sync = (timezone.now() - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    resp = _client(user).get(SYNC_URL, {"last_sync": last_sync})

    assert resp.status_code == 200
    data = resp.json()
    ids = [r["id"] for r in data["animals"]]
    assert str(a2.pk) in ids
    assert str(a1.pk) not in ids


@pytest.mark.django_db
def test_push_nuevo_registro(tenant_admin):
    tenant, user = tenant_admin
    new_id = str(uuid.uuid4())

    body = {
        "animals": [
            {
                "id": new_id,
                "code": "OFFLINE1",
                "name": "Offline Animal",
                "type": "bovino",
                "breed": "Holstein",
                "birth_date": "2021-05-01",
                "weight_kg": "300.00",
                "health_status": "sano",
                "location": "Potrero 3",
                "purchase_price": "800000",
                "version": 1,
            }
        ]
    }

    resp = _client(user).post(SYNC_URL, body, format="json")

    assert resp.status_code == 200
    data = resp.json()
    assert new_id in data["accepted"]
    assert Animal.objects.filter(pk=new_id, tenant=tenant).exists()


@pytest.mark.django_db
def test_push_conflicto_servidor_gana(tenant_admin):
    tenant, user = tenant_admin
    animal = _make_animal(tenant, code="CONFLICT1")
    Animal.objects.filter(pk=animal.pk).update(version=5)
    animal.refresh_from_db()

    body = {
        "animals": [
            {
                "id": str(animal.pk),
                "code": "CONFLICT1",
                "name": "Client Version",
                "type": "bovino",
                "breed": "Holstein",
                "birth_date": "2020-01-01",
                "weight_kg": "400.00",
                "health_status": "sano",
                "location": "Potrero X",
                "purchase_price": "1000000",
                "version": 2,
            }
        ]
    }

    resp = _client(user).post(SYNC_URL, body, format="json")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["conflicts"]) == 1
    assert data["conflicts"][0]["id"] == str(animal.pk)
    assert len(data["accepted"]) == 0
    animal.refresh_from_db()
    assert animal.name != "Client Version"


@pytest.mark.django_db
def test_soft_delete_via_sync(tenant_admin):
    tenant, user = tenant_admin
    animal = _make_animal(tenant, code="DEL1")
    assert animal.deleted_at is None

    body = {
        "animals": [
            {
                "id": str(animal.pk),
                "code": "DEL1",
                "name": animal.name,
                "type": "bovino",
                "breed": "Holstein",
                "birth_date": "2020-01-01",
                "weight_kg": "450.00",
                "health_status": "sano",
                "location": "Potrero 1",
                "purchase_price": "1500000",
                "version": 1,
                "deleted_at": timezone.now().isoformat(),
            }
        ]
    }

    resp = _client(user).post(SYNC_URL, body, format="json")

    assert resp.status_code == 200
    data = resp.json()
    assert str(animal.pk) in data["accepted"]

    animal.refresh_from_db()
    assert animal.deleted_at is not None

    pull_resp = _client(user).get("/api/v1/animals/")
    animals_data = pull_resp.json()
    if isinstance(animals_data, dict):
        animals_data = animals_data.get("results", [])
    animal_ids = [a["id"] for a in animals_data]
    assert str(animal.pk) not in animal_ids

    sync_resp = _client(user).get(SYNC_URL)
    sync_ids = [a["id"] for a in sync_resp.json()["animals"]]
    assert str(animal.pk) in sync_ids
