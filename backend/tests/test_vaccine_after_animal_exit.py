"""Un animal que salió del hato admite eventos con fecha hasta su salida, no después.

La regla corre por REST, por el importe y por `/sync/`. En un update solo se
comprueba si cambia la fecha o el animal.
"""

from datetime import datetime, time, timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility
from health.models import VaccineRecord

pytestmark = pytest.mark.no_default_costs

URL = "/api/v1/health/vaccines/"
TODAY = timezone.localdate()
EXIT = TODAY - timedelta(days=10)


def _at(day):
    return timezone.make_aware(datetime.combine(day, time(9, 0))).isoformat()


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Salida", plan="semilla")
    facility = Facility.objects.create(tenant=tenant, name="Sede")
    admin = User.objects.create_user(
        email="a@salida.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        position="Veterinario",
    )
    sold = Animal.objects.create(
        tenant=tenant,
        facility=facility,
        code="VEN-1",
        name="Vendida",
        type="bovino",
        breed="x",
        birth_date=TODAY - timedelta(days=900),
        weight_kg=1,
        location="x",
        purchase_price=0,
        exit_reason="venta",
        sale_value=100,
        exited_at=EXIT,
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {"tenant": tenant, "admin": admin, "animal": sold, "client": client}


def _body(w, day, **extra):
    return {
        "animal": str(w["animal"].id),
        "vaccine_name": "Aftosa",
        "applied_at": _at(day),
        "expires_at": (day + timedelta(days=30)).isoformat(),
        "result": "exitoso",
        "dose": "1",
        "unit": "ml",
        "treatment_cost": "0",
        "event_type": "vacunacion",
        "responsible": str(w["admin"].id),
        "hours_worked": "0",
        **extra,
    }


def test_rest_accepts_up_to_the_exit_day_and_refuses_after(world):
    c = world["client"]
    assert c.post(URL, _body(world, EXIT), format="json").status_code == 201
    assert c.post(URL, _body(world, EXIT - timedelta(days=3)), format="json").status_code == 201
    resp = c.post(URL, _body(world, EXIT + timedelta(days=1)), format="json")
    assert resp.status_code == 400
    assert EXIT.isoformat() in str(resp.data["errors"]["applied_at"])


def test_import_refuses_a_row_after_the_exit(world):
    row = {
        "animal_code": "VEN-1",
        "vaccine_name": "Aftosa",
        "applied_at": (EXIT + timedelta(days=2)).isoformat(),
        "expires_at": (EXIT + timedelta(days=40)).isoformat(),
        "result": "exitoso",
        "dose": "1",
        "unit": "ml",
        "treatment_cost": "0",
    }
    resp = world["client"].post(f"{URL}import/", {"records": [row]}, format="json")
    assert resp.status_code == 400
    assert VaccineRecord.objects.count() == 0


def test_sync_rejects_a_record_after_the_exit(world):
    record = {
        "id": "7d6a7e55-0c55-4e31-8d8b-0a0a0a0a0a0c",
        "version": 1,
        **_body(world, EXIT + timedelta(days=1)),
    }
    resp = world["client"].post("/api/v1/sync/", {"vaccine_records": [record]}, format="json")
    assert resp.data["accepted"] == []
    assert "applied_at" in resp.data["rejected"][0]["errors"]


def test_an_older_record_stays_editable_but_its_date_cannot_move_past_the_exit(world):
    record = VaccineRecord.objects.create(
        tenant=world["tenant"],
        animal=world["animal"],
        vaccine_name="Aftosa",
        applied_at=timezone.make_aware(datetime.combine(EXIT + timedelta(days=2), time(9))),
        expires_at=EXIT + timedelta(days=40),
        result="exitoso",
    )
    c = world["client"]
    ok = c.patch(f"{URL}{record.id}/", {"notes": "Sin cambio de fecha"}, format="json")
    assert ok.status_code == 200, ok.data
    moved = c.patch(
        f"{URL}{record.id}/", {"applied_at": _at(EXIT + timedelta(days=3))}, format="json"
    )
    assert moved.status_code == 400
