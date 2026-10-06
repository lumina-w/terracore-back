"""`supply_used` de una vacuna: solo un insumo vivo de una sede permitida.

Por REST y por el push de `/sync/` (comparten serializer y descuento)."""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply

pytestmark = pytest.mark.django_db

VACCINES_URL = "/api/v1/health/vaccines/"
SYNC_URL = "/api/v1/sync/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return c


@pytest.fixture
def world():
    tenant = Tenant.objects.create(name="Finca Insumos", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    scoped = User.objects.create_user(
        email="scoped@insumos.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    animal = Animal.objects.create(
        tenant=tenant,
        facility=a,
        code="ANI-1",
        name="Lola",
        type="bovino",
        breed="Holstein",
        birth_date=timezone.localdate() - timedelta(days=900),
        weight_kg=Decimal("400"),
        purchase_price=Decimal("0"),
        location="Potrero",
    )
    return {"tenant": tenant, "a": a, "b": b, "scoped": scoped, "animal": animal}


def _supply(world, facility, name="Aftosa", deleted=False):
    return Supply.objects.create(
        tenant=world["tenant"],
        facility=facility,
        name=name,
        category="medicamento",
        quantity=Decimal("10"),
        min_quantity=0,
        unit="dosis",
        deleted_at=timezone.now() if deleted else None,
    )


def _payload(world, supply):
    today = timezone.localdate()
    return {
        "animal": str(world["animal"].pk),
        "vaccine_name": "Aftosa",
        "applied_at": str(today),
        "expires_at": str(today + timedelta(days=90)),
        "supply_used": str(supply.pk),
        "quantity_used": "2",
    }


def _assert_untouched(supply):
    supply.refresh_from_db()
    assert supply.quantity == Decimal("10")
    assert not StockMovement.objects.filter(supply=supply).exists()
    assert not VaccineRecord.objects.filter(supply_used=supply).exists()


class TestRest:
    def test_permitted_facility_supply_is_discounted(self, world):
        supply = _supply(world, world["a"])
        resp = _client(world["scoped"]).post(VACCINES_URL, _payload(world, supply), format="json")
        assert resp.status_code == 201, resp.content
        supply.refresh_from_db()
        assert supply.quantity == Decimal("8")

    def test_other_facility_supply_is_rejected(self, world):
        supply = _supply(world, world["b"])
        resp = _client(world["scoped"]).post(VACCINES_URL, _payload(world, supply), format="json")
        assert resp.status_code == 400
        assert "supply_used" in resp.json()["errors"]
        _assert_untouched(supply)

    def test_supply_without_facility_is_rejected_for_scoped_user(self, world):
        supply = _supply(world, None)
        resp = _client(world["scoped"]).post(VACCINES_URL, _payload(world, supply), format="json")
        assert resp.status_code == 400
        _assert_untouched(supply)

    def test_deleted_supply_is_rejected(self, world):
        supply = _supply(world, world["a"], deleted=True)
        resp = _client(world["scoped"]).post(VACCINES_URL, _payload(world, supply), format="json")
        assert resp.status_code == 400
        assert "supply_used" in resp.json()["errors"]
        _assert_untouched(supply)

    def test_unrestricted_user_may_use_supply_without_facility(self, world):
        boss = User.objects.create_user(
            email="boss@insumos.com",
            password="pass1234",
            tenant=world["tenant"],
            role=User.Role.ADMIN,
        )
        supply = _supply(world, None)
        resp = _client(boss).post(VACCINES_URL, _payload(world, supply), format="json")
        assert resp.status_code == 201, resp.content


class TestSyncPush:
    def _push(self, world, supply):
        record = {"id": str(uuid.uuid4()), **_payload(world, supply)}
        resp = _client(world["scoped"]).post(SYNC_URL, {"vaccine_records": [record]}, format="json")
        assert resp.status_code == 200, resp.content
        return record, resp.json()

    def test_permitted_supply_is_accepted(self, world):
        supply = _supply(world, world["a"])
        record, data = self._push(world, supply)
        assert data["accepted"] == [record["id"]], data
        supply.refresh_from_db()
        assert supply.quantity == Decimal("8")

    @pytest.mark.parametrize("kind", ["other_facility", "no_facility", "deleted"])
    def test_forbidden_supply_is_rejected(self, world, kind):
        supply = {
            "other_facility": lambda: _supply(world, world["b"]),
            "no_facility": lambda: _supply(world, None),
            "deleted": lambda: _supply(world, world["a"], deleted=True),
        }[kind]()
        record, data = self._push(world, supply)
        assert data["accepted"] == []
        assert [r["id"] for r in data["rejected"]] == [record["id"]]
        _assert_untouched(supply)


class TestDiscountLock:
    def test_discount_refuses_a_deleted_supply(self, world):
        from rest_framework.exceptions import ValidationError

        from health.services import discount_vaccine_supply

        supply = _supply(world, world["a"], deleted=True)
        with pytest.raises(ValidationError):
            discount_vaccine_supply(world["tenant"], supply, Decimal("1"), world["scoped"])
        _assert_untouched(supply)
