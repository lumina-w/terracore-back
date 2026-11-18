"""Moving a catalog place to another facility takes its records along."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal, AnimalLocation
from core.models import Tenant
from facilities.models import Facility, Location
from inventory.models import Supply

LOCATIONS = "/api/v1/facilities/locations/"


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="Rancho Alto", plan="profesional")
    admin = User.objects.create_user(
        email="admin@rancho.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    north = Facility.objects.create(tenant=tenant, name="Finca Norte")
    south = Facility.objects.create(tenant=tenant, name="Finca Sur")
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    place = Location.objects.create(tenant=tenant, facility=north, name="Potrero 1")
    return {"tenant": tenant, "north": north, "south": south, "client": client, "place": place}


def _animal(farm, code, location="Potrero 1", facility=None):
    return Animal.objects.create(
        tenant=farm["tenant"],
        facility=facility or farm["north"],
        code=code,
        name=code,
        type="bovino",
        breed="Holstein",
        sex="hembra",
        birth_date="2024-01-01",
        acquired_at="2024-01-01",
        weight_kg="300",
        purchase_price="0",
        location=location,
    )


def _move(farm, facility):
    return farm["client"].patch(
        f"{LOCATIONS}{farm['place'].pk}/", {"facility": str(facility.pk)}, format="json"
    )


def test_moving_a_place_moves_its_records_and_logs_the_animal_move(farm):
    cow = _animal(farm, "BOV-001", location="potrero 1")
    other = _animal(farm, "BOV-002", location="Potrero 2")
    supply = Supply.objects.create(
        tenant=farm["tenant"],
        facility=farm["north"],
        name="Sal",
        category="alimento",
        unit="kg",
        location="Potrero 1",
    )
    res = _move(farm, farm["south"])
    assert res.status_code == 200, res.data
    farm["place"].refresh_from_db()
    cow.refresh_from_db()
    other.refresh_from_db()
    supply.refresh_from_db()
    assert farm["place"].facility == farm["south"]
    assert cow.facility == farm["south"]
    assert supply.facility == farm["south"]
    assert other.facility == farm["north"]
    assert AnimalLocation.objects.filter(animal=cow, facility=farm["south"]).exists()


def test_a_place_cannot_move_to_an_inactive_facility(farm):
    farm["south"].is_active = False
    farm["south"].save()
    res = _move(farm, farm["south"])
    assert res.status_code == 400
    assert "inactiva" in str(res.data["errors"]["facility"])


def test_the_target_facility_cannot_already_have_that_name(farm):
    Location.objects.create(tenant=farm["tenant"], facility=farm["south"], name="POTRERO 1")
    res = _move(farm, farm["south"])
    assert res.status_code == 400
    assert "name" in res.data["errors"]
    cow = _animal(farm, "BOV-003")
    cow.refresh_from_db()
    assert cow.facility == farm["north"]
