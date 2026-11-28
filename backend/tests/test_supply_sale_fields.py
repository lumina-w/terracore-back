"""Sale data lives on the stock movement, not on the supply.

`SupplySerializer` once listed `sale_*` fields the `Supply` model does not have,
so every supplies endpoint raised ImproperlyConfigured (500). The sale is read
back from the movement the `sell` action records.
"""

from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility
from inventory.models import Supply


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Ventas", plan="profesional")
    facility = Facility.objects.create(tenant=tenant, name="Sede A")
    admin = User.objects.create_user(
        email="a@ventas.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    supply = Supply.objects.create(
        tenant=tenant,
        facility=facility,
        code="I-1",
        name="Urea",
        category="fertilizante",
        quantity=Decimal("10"),
        unit="kg",
        unit_cost=Decimal("1000"),
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return {"client": client, "supply": supply}


def test_supplies_list_responds(world):
    resp = world["client"].get("/api/v1/inventory/supplies/")
    assert resp.status_code == 200, resp.data


def test_sell_returns_sale_on_movement(world):
    supply = world["supply"]
    resp = world["client"].post(
        f"/api/v1/inventory/supplies/{supply.id}/sell/",
        {"quantity": "4", "unit_price": "2500", "sale_date": "2026-11-20", "customer": "Don Pepe"},
        format="json",
    )
    assert resp.status_code == 200, resp.data
    assert "sale_date" not in resp.data["supply"]
    movement = resp.data["movement"]
    assert movement["sale_date"] == "2026-11-20"
    assert Decimal(movement["sale_unit_price"]) == Decimal("2500")
    assert Decimal(movement["sale_total"]) == Decimal("10000")
    assert movement["sale_customer"] == "Don Pepe"
    assert Decimal(resp.data["supply"]["quantity"]) == Decimal("6")
