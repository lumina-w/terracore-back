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


# ── Pull: last_sync, paginación y sede ─────────────────────────────────────


@pytest.mark.django_db
def test_pull_acepta_el_server_timestamp_que_emite(tenant_admin):
    """El cliente reenvía `server_timestamp` tal cual (`+00:00`): antes no se
    parseaba y cada pull era completo."""
    tenant, user = tenant_admin
    old = _make_animal(tenant, code="OLD2")
    Animal.objects.filter(pk=old.pk).update(updated_at=timezone.now() - timedelta(hours=1))

    first = _client(user).get(SYNC_URL).json()
    assert "+00:00" in first["server_timestamp"]
    new = _make_animal(tenant, code="NEW2")

    resp = _client(user).get(SYNC_URL, {"last_sync": first["server_timestamp"]})

    ids = [r["id"] for r in resp.json()["animals"]]
    assert ids == [str(new.pk)]


@pytest.mark.parametrize(
    "raw",
    [
        "2026-09-25T10:00:00+00:00",
        "2026-09-25T05:00:00-05:00",
        "2026-09-25T10:00:00.000000Z",
        "2026-09-25T10:00:00Z",
        "2026-09-25T10:00:00",
        "2026-09-25T10:00:00 00:00",
    ],
)
def test_parse_sync_timestamp_acepta_iso_8601(raw):
    from datetime import UTC, datetime

    from sync.services import parse_sync_timestamp

    assert parse_sync_timestamp(raw) == datetime(2026, 9, 25, 10, 0, tzinfo=UTC)


def test_parse_sync_timestamp_basura_es_none():
    from sync.services import parse_sync_timestamp

    assert parse_sync_timestamp("ayer") is None
    assert parse_sync_timestamp("") is None


@pytest.mark.django_db
def test_pull_pagina_sin_perder_filas_con_el_mismo_updated_at(tenant_admin, monkeypatch):
    """Cinco filas con el mismo `updated_at` y páginas de 2: con un corte solo
    por timestamp se perderían las que quedan al otro lado de cada página."""
    monkeypatch.setattr("sync.services.PAGE_SIZE", 2)
    tenant, user = tenant_admin
    animals = [_make_animal(tenant, code=f"P{i}") for i in range(5)]
    same = timezone.now() - timedelta(minutes=5)
    Animal.objects.filter(tenant=tenant).update(updated_at=same)

    seen = []
    params = {}
    for _ in range(10):
        data = _client(user).get(SYNC_URL, params).json()
        seen.extend(r["id"] for r in data["animals"])
        if not data.get("animals_has_more"):
            assert "animals_cursor" not in data
            break
        params = {"models": "animals", "animals_cursor": data["animals_cursor"]}

    assert sorted(seen) == sorted(str(a.pk) for a in animals)
    assert len(seen) == len(set(seen))


@pytest.mark.django_db
def test_pull_models_limita_los_modelos(tenant_admin):
    _, user = tenant_admin
    data = _client(user).get(SYNC_URL, {"models": "animals,tools"}).json()
    assert set(data) == {"server_timestamp", "facility_scope", "animals", "tools"}


@pytest.mark.django_db
def test_pull_cursor_invalido_es_400(tenant_admin):
    _, user = tenant_admin
    resp = _client(user).get(SYNC_URL, {"animals_cursor": "nada"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "El cursor de sincronización no es válido."


@pytest.mark.django_db
def test_pull_acotado_a_las_sedes_permitidas(tenant_admin):
    from facilities.models import Facility, UserFacilityPermission
    from health.models import VaccineRecord
    from inventory.models import Supply, Tool
    from production.models import ProductionBatch

    tenant, _ = tenant_admin
    # `tools` es un módulo Profesional+: el pull no lo entrega a un tenant Semilla.
    tenant.plan = Tenant.Plan.PROFESIONAL
    tenant.save(update_fields=["plan"])
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    scoped = User.objects.create_user(
        email="scoped@syncfarm.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)

    mine = {}
    for facility, tag in ((a, "A"), (b, "B"), (None, "N")):
        animal = _make_animal(tenant, code=f"S{tag}", facility=facility)
        supply = Supply.objects.create(
            tenant=tenant, name=f"Sal {tag}", category="alimento", unit="kg", facility=facility
        )
        tool = Tool.objects.create(tenant=tenant, name=f"Pala {tag}", facility=facility)
        batch = ProductionBatch.objects.create(
            tenant=tenant,
            date=date(2026, 1, 1),
            product_type="leche",
            quantity=Decimal("1"),
            unit="L",
            facility=facility,
        )
        vaccine = VaccineRecord.objects.create(
            tenant=tenant,
            animal=animal,
            vaccine_name="Aftosa",
            applied_at=timezone.now(),
            expires_at=date(2027, 1, 1),
        )
        if tag == "A":
            mine = {
                "animals": animal,
                "supplies": supply,
                "tools": tool,
                "production_batches": batch,
                "vaccine_records": vaccine,
            }

    data = _client(scoped).get(SYNC_URL).json()

    for key, obj in mine.items():
        assert [r["id"] for r in data[key]] == [str(obj.pk)], key
