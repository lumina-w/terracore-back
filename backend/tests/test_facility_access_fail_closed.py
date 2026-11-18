"""Retirar la última sede de un usuario acotado no le abre todo el tenant.

Antes, `permitted_facility_ids` respondía `None` (sin restricción) cuando el usuario
no tenía filas de `UserFacilityPermission`, así que quitarle su última sede lo dejaba
viendo el consolidado entero. Ahora el primer permiso marca al usuario como acotado
(`User.facility_access_restricted`) y esa marca no se pierde al retirar accesos.
"""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from facilities.services import FACILITY_NOT_PERMITTED_MSG, permitted_facility_ids

ANIMALS_URL = "/api/v1/animals/"
PERMISSIONS_URL = "/api/v1/facilities/permissions/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Acotada", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    boss = User.objects.create_user(
        email="boss@acotada.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    scoped = User.objects.create_user(
        email="scoped@acotada.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    free = User.objects.create_user(
        email="free@acotada.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    for facility, tag in ((a, "A"), (b, "B")):
        Animal.objects.create(
            tenant=tenant,
            code=f"ANI-{tag}",
            name=f"Animal {tag}",
            type="bovino",
            breed="Brahman",
            birth_date=date(2020, 1, 15),
            weight_kg=Decimal("500.00"),
            location="establo",
            purchase_price=Decimal("1000.00"),
            facility=facility,
        )
    permission = UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    return {
        "tenant": tenant,
        "a": a,
        "b": b,
        "boss": boss,
        "scoped": scoped,
        "free": free,
        "permission": permission,
    }


def test_first_permission_marks_the_user_as_restricted(world):
    world["scoped"].refresh_from_db()
    world["free"].refresh_from_db()
    assert world["scoped"].facility_access_restricted is True
    assert world["free"].facility_access_restricted is False


def test_user_never_restricted_still_sees_everything(world):
    assert permitted_facility_ids(world["free"]) is None
    resp = _api(world["free"]).get(ANIMALS_URL)
    assert resp.status_code == 200
    assert {r["code"] for r in _rows(resp.data)} == {"ANI-A", "ANI-B"}


def test_removing_the_last_access_leaves_the_user_with_no_facility(world):
    resp = _api(world["boss"]).delete(f"{PERMISSIONS_URL}{world['permission'].pk}/")
    assert resp.status_code == 204

    scoped = User.objects.get(pk=world["scoped"].pk)
    assert permitted_facility_ids(scoped) == set()

    resp = _api(scoped).get(ANIMALS_URL)
    assert resp.status_code == 200
    assert _rows(resp.data) == []


def test_restricted_user_without_facilities_cannot_write_into_one(world):
    world["permission"].delete()
    scoped = User.objects.get(pk=world["scoped"].pk)
    resp = _api(scoped).post(
        ANIMALS_URL,
        {
            "code": "ANI-NEW",
            "name": "Nuevo",
            "type": "bovino",
            "breed": "Brahman",
            "birth_date": "2021-03-01",
            "weight_kg": "400.00",
            "location": "establo",
            "purchase_price": "1500000.00",
            "acquired_at": "2021-03-01",
            "facility": str(world["b"].pk),
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]
    assert not Animal.objects.filter(code="ANI-NEW").exists()


def test_granting_again_restores_only_that_facility(world):
    world["permission"].delete()
    resp = _api(world["boss"]).post(
        PERMISSIONS_URL,
        {"user": str(world["scoped"].pk), "facility": str(world["b"].pk)},
        format="json",
    )
    assert resp.status_code == 201
    scoped = User.objects.get(pk=world["scoped"].pk)
    resp = _api(scoped).get(ANIMALS_URL)
    assert {r["code"] for r in _rows(resp.data)} == {"ANI-B"}


def test_admin_is_never_restricted_even_if_marked(world):
    User.objects.filter(pk=world["boss"].pk).update(facility_access_restricted=True)
    boss = User.objects.get(pk=world["boss"].pk)
    assert permitted_facility_ids(boss) is None


FACILITIES_URL = "/api/v1/facilities/"
SYNC_URL = "/api/v1/sync/"


def test_deleting_a_facility_drops_its_accesses_and_keeps_the_user_restricted(world):
    resp = _api(world["boss"]).delete(f"{FACILITIES_URL}{world['a'].pk}/")
    assert resp.status_code == 204

    assert not UserFacilityPermission.objects.filter(facility=world["a"]).exists()
    scoped = User.objects.get(pk=world["scoped"].pk)
    assert permitted_facility_ids(scoped) == set()
    assert _rows(_api(scoped).get(ANIMALS_URL).data) == []


def test_deleting_a_facility_through_sync_drops_its_accesses(world):
    facility = world["a"]
    resp = _api(world["boss"]).post(
        SYNC_URL,
        {
            "facilities": [
                {"id": str(facility.pk), "version": facility.version, "deleted_at": "2026-01-01"}
            ]
        },
        format="json",
    )
    assert resp.status_code == 200, resp.data
    assert resp.data["rejected"] == []
    facility.refresh_from_db()
    assert facility.deleted_at is not None
    assert not UserFacilityPermission.objects.filter(facility=facility).exists()
    scoped = User.objects.get(pk=world["scoped"].pk)
    assert permitted_facility_ids(scoped) == set()


def test_restricted_user_without_facilities_pulls_no_facility_records(world):
    world["permission"].delete()
    scoped = User.objects.get(pk=world["scoped"].pk)
    resp = _api(scoped).get(SYNC_URL)
    assert resp.status_code == 200
    assert resp.data["animals"] == []
