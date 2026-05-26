"""Animal CRUD, required fields validation, purchase_price, and filters."""

from datetime import date
from decimal import Decimal

import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from rest_framework.test import APIClient

ANIMALS_URL = "/api/v1/animals/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmAnimals")
    user = User.objects.create_user(
        email="admin@farmanimals.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _full_payload(code="T1", **overrides):
    payload = {
        "code": code,
        "name": "Test Animal",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2020-01-15",
        "weight_kg": "500.00",
        "health_status": "sano",
        "location": "establo_norte",
        "purchase_price": "2000000.00",
    }
    payload.update(overrides)
    return payload


def _make_animal(tenant, code, **kwargs):
    defaults = {
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": date(2020, 1, 15),
        "weight_kg": Decimal("500.00"),
        "location": "establo_norte",
        "purchase_price": Decimal("2000000.00"),
    }
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, code=code, **defaults)


# ── Required fields validation ─────────────────────────────────────────────────


@pytest.mark.django_db
class TestRequiredFields:
    def test_missing_breed_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["breed"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "breed" in resp.data

    def test_missing_birth_date_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["birth_date"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "birth_date" in resp.data

    def test_missing_weight_kg_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["weight_kg"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "weight_kg" in resp.data

    def test_missing_location_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["location"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "location" in resp.data

    def test_missing_purchase_price_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["purchase_price"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "purchase_price" in resp.data

    def test_all_fields_present_returns_201(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(ANIMALS_URL, _full_payload(), format="json")
        assert resp.status_code == 201


# ── purchase_price in API responses ───────────────────────────────────────────


@pytest.mark.django_db
class TestPurchasePrice:
    def test_post_response_includes_purchase_price(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(ANIMALS_URL, _full_payload(), format="json")
        assert resp.status_code == 201
        assert "purchase_price" in resp.data
        assert resp.data["purchase_price"] == "2000000.00"

    def test_get_list_includes_purchase_price(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P1", purchase_price=Decimal("1500000.00"))
        resp = _client(user).get(ANIMALS_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert "purchase_price" in resp.data[0]
        assert Decimal(resp.data[0]["purchase_price"]) == Decimal("1500000.00")

    def test_get_detail_includes_purchase_price(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "P2", purchase_price=Decimal("3000000.00"))
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/")
        assert resp.status_code == 200
        assert Decimal(resp.data["purchase_price"]) == Decimal("3000000.00")


# ── Filters ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestFilters:
    def test_filter_by_location(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "L1", location="establo_norte")
        _make_animal(tenant, "L2", location="gallinero")
        resp = _client(user).get(ANIMALS_URL, {"location": "establo_norte"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["location"] == "establo_norte"

    def test_filter_location_invalid_returns_400(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).get(ANIMALS_URL, {"location": "invalido"})
        assert resp.status_code == 400

    def test_filter_weight_min(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "W1", weight_kg=Decimal("300.00"))
        _make_animal(tenant, "W2", weight_kg=Decimal("600.00"))
        resp = _client(user).get(ANIMALS_URL, {"weight_min": "500"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["weight_kg"]) >= Decimal("500")

    def test_filter_weight_max(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "W3", weight_kg=Decimal("300.00"))
        _make_animal(tenant, "W4", weight_kg=Decimal("600.00"))
        resp = _client(user).get(ANIMALS_URL, {"weight_max": "400"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["weight_kg"]) <= Decimal("400")

    def test_filter_weight_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "W5", weight_kg=Decimal("200.00"))
        _make_animal(tenant, "W6", weight_kg=Decimal("400.00"))
        _make_animal(tenant, "W7", weight_kg=Decimal("700.00"))
        resp = _client(user).get(ANIMALS_URL, {"weight_min": "300", "weight_max": "500"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["weight_kg"]) == Decimal("400.00")

    def test_filter_price_min(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P1", purchase_price=Decimal("1000000.00"))
        _make_animal(tenant, "P2", purchase_price=Decimal("3000000.00"))
        resp = _client(user).get(ANIMALS_URL, {"price_min": "2000000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["purchase_price"]) >= Decimal("2000000")

    def test_filter_price_max(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P3", purchase_price=Decimal("1000000.00"))
        _make_animal(tenant, "P4", purchase_price=Decimal("3000000.00"))
        resp = _client(user).get(ANIMALS_URL, {"price_max": "2000000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["purchase_price"]) <= Decimal("2000000")

    def test_filter_price_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P5", purchase_price=Decimal("500000.00"))
        _make_animal(tenant, "P6", purchase_price=Decimal("2000000.00"))
        _make_animal(tenant, "P7", purchase_price=Decimal("5000000.00"))
        resp = _client(user).get(ANIMALS_URL, {"price_min": "1000000", "price_max": "3000000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["purchase_price"]) == Decimal("2000000.00")
