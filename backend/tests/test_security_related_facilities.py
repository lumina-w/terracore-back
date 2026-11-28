import pytest

from accounts.models import User
from facilities.models import Facility
from tests.test_batch_origin_and_stock import _animal, _eggs
from tests.test_vaccine_supply_scope import VACCINES_URL, _client, _payload, _supply

pytest_plugins = ["tests.test_batch_origin_and_stock", "tests.test_vaccine_supply_scope"]


@pytest.mark.django_db
def test_batch_rejects_animal_from_another_facility(farm):
    other = Facility.objects.create(tenant=farm["tenant"], name="Other")
    own = _animal(farm, "AVI-011")
    foreign = _animal(farm, "AVI-012", facility=other)
    assert _eggs(farm, [foreign]).status_code == 400
    response = _eggs(farm, [own])
    assert response.status_code == 201, response.data


@pytest.mark.django_db
def test_health_rejects_other_facility_supply_for_admin(world):
    admin = User.objects.create_user(
        email="admin-scope@example.com", password="pass1234", tenant=world["tenant"], role="admin"
    )
    client = _client(admin)
    foreign = _supply(world, world["b"], name="Foreign")
    own = _supply(world, world["a"])
    assert client.post(VACCINES_URL, _payload(world, foreign), format="json").status_code == 400
    response = client.post(VACCINES_URL, _payload(world, own), format="json")
    assert response.status_code == 201, response.data


@pytest.mark.django_db
def test_animal_mother_must_be_in_same_facility(world):
    from datetime import timedelta

    from django.utils import timezone

    from animals.models import Animal
    from tests.test_animal_import_mother import _row

    admin = User.objects.create_user(
        email="mother-scope@example.com", password="pass1234", tenant=world["tenant"], role="admin"
    )
    client = _client(admin)
    mother = Animal.objects.create(
        tenant=world["tenant"],
        facility=world["b"],
        code="MOM",
        name="Mother",
        type="bovino",
        breed="Holstein",
        sex="hembra",
        birth_date=timezone.localdate() - timedelta(days=2000),
        weight_kg=400,
        purchase_price=0,
    )
    body = {
        **_row("CALF"),
        "facility": str(world["a"].pk),
        "mother": str(mother.pk),
        "purposes": ["leche"],
    }
    response = client.post("/api/v1/animals/", body, format="json")
    assert response.status_code == 400
    mother.facility = world["a"]
    mother.save(update_fields=["facility"])
    response = client.post("/api/v1/animals/", body, format="json")
    assert response.status_code == 201, response.data


@pytest.mark.django_db
def test_batch_crop_must_match_facility(farm):
    from tests.test_batch_origin_and_stock import TestCropOrigin

    helper = TestCropOrigin()
    other = Facility.objects.create(tenant=farm["tenant"], name="Other")
    wrong = helper._crop(farm, facility=other, code="BEB-002")
    own = helper._crop(farm)
    assert helper._coffee(farm, wrong).status_code == 400
    response = helper._coffee(farm, own)
    assert response.status_code == 201, response.data
