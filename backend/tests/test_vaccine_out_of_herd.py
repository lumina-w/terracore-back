"""Una próxima dosis de un animal que ya salió del hato no cuenta.

Un animal dado de baja (venta, muerte u otro), fallecido o borrado nunca va a
recibir su próxima dosis: sus registros no son vencidos ni por vencer en el
listado (`?expired=true`, `?due_soon=true`), en las propiedades del registro,
en el Panel ni en el resumen de salud del animal.
"""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility
from health.models import VaccineRecord

TODAY = timezone.localdate()
URL = "/api/v1/health/vaccines/"


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Hato", plan="semilla")
    facility = Facility.objects.create(tenant=tenant, name="Sede")
    admin = User.objects.create_user(
        email="a@hato.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {"tenant": tenant, "facility": facility, "client": client}


def _animal(w, code, **extra):
    return Animal.objects.create(
        tenant=w["tenant"],
        facility=w["facility"],
        code=code,
        name=code,
        type="bovino",
        breed="x",
        birth_date=TODAY - timedelta(days=900),
        weight_kg=1,
        location="x",
        purchase_price=0,
        **extra,
    )


def _record(w, animal, days):
    return VaccineRecord.objects.create(
        tenant=w["tenant"],
        animal=animal,
        vaccine_name="Aftosa",
        applied_at=timezone.now() - timedelta(days=60),
        expires_at=TODAY + timedelta(days=days),
        result="exitoso",
    )


def _out_of_herd(w):
    """Un animal por cada forma de salir del hato, más uno que sigue en él."""
    sold = _animal(
        w, "VEN", exit_reason="venta", sale_value=100, exited_at=TODAY - timedelta(days=1)
    )
    dead = _animal(
        w,
        "MUE",
        exit_reason="muerte",
        health_status=Animal.HealthStatus.FALLECIDO,
        exited_at=TODAY - timedelta(days=1),
    )
    deleted = _animal(w, "BOR")
    deleted.soft_delete()
    active = _animal(w, "ACT")
    return [sold, dead, deleted], active


def _codes(response):
    data = response.json()
    rows = data["results"] if isinstance(data, dict) and "results" in data else data
    return sorted(r["animal"] for r in rows)


def test_expired_list_leaves_out_animals_out_of_the_herd(world):
    gone, active = _out_of_herd(world)
    for animal in [*gone, active]:
        _record(world, animal, -5)

    res = world["client"].get(URL, {"expired": "true"})

    assert res.status_code == 200
    assert _codes(res) == [str(active.id)]


def test_due_soon_list_leaves_out_animals_out_of_the_herd(world):
    gone, active = _out_of_herd(world)
    for animal in [*gone, active]:
        _record(world, animal, 10)

    res = world["client"].get(URL, {"due_soon": "true"})

    assert res.status_code == 200
    assert _codes(res) == [str(active.id)]


def test_record_flags_are_false_once_the_animal_leaves(world):
    animal = _animal(world, "A1")
    expired = _record(world, animal, -5)
    due = _record(world, animal, 10)
    assert expired.is_expired and due.is_due_soon

    animal.exit_reason = "otro"
    animal.exit_note = "Prestado"
    animal.exited_at = TODAY
    animal.save()
    expired.refresh_from_db()
    due.refresh_from_db()

    assert not expired.is_expired
    assert not due.is_due_soon


def test_dashboard_counts_only_the_herd(world):
    gone, active = _out_of_herd(world)
    for animal in [*gone, active]:
        _record(world, animal, -5)
        _record(world, animal, 10)

    res = world["client"].get("/api/v1/dashboard/")

    assert res.status_code == 200
    body = res.json()
    metrics = body.get("data", body)
    assert metrics["vaccines_expired"] == 1
    assert metrics["vaccines_due_soon"] == 1


def test_animal_health_lists_no_upcoming_booster_after_exit(world):
    animal = _animal(world, "A2")
    _record(world, animal, 10)
    url = f"/api/v1/animals/{animal.id}/health/"
    assert len(world["client"].get(url).json()["upcoming_boosters"]) == 1

    animal.exit_reason = "venta"
    animal.sale_value = 50
    animal.exited_at = TODAY
    animal.save()

    assert world["client"].get(url).json()["upcoming_boosters"] == []
