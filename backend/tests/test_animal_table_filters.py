"""Filters and ordering behind the acquisition and exit columns of the Animales table."""

from datetime import date
from decimal import Decimal

import pytest
from django.http import QueryDict
from rest_framework.exceptions import ValidationError

from accounts.models import User
from animals.models import Animal
from animals.services import get_filtered_animals
from core.models import Tenant

pytestmark = pytest.mark.django_db


@pytest.fixture
def herd(db):
    tenant = Tenant.objects.create(name="Columnas")
    user = User.objects.create_user(
        email="admin@columnas.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )

    def animal(code, **extra):
        defaults = {
            "tenant": tenant,
            "code": code,
            "name": code,
            "type": "bovino",
            "breed": "Holstein",
            "sex": "hembra",
            "birth_date": date(2023, 1, 1),
            "health_status": "sano",
            "purchase_price": Decimal("0"),
            "weight_kg": Decimal("300"),
            "location": "Potrero 1",
        }
        return Animal.objects.create(**(defaults | extra))

    sold = animal(
        "BOV-001",
        sex="hembra",
        breed="Holstein",
        location="Potrero 1",
        acquired_at=date(2024, 1, 1),
        purchase_price=Decimal("1000000"),
        exit_reason="venta",
        exited_at=date(2026, 3, 1),
        sale_value=Decimal("2000000"),
        health_before_exit="sano",
    )
    other = animal(
        "BOV-002",
        sex="macho",
        breed="Brahman",
        location="Potrero 2",
        acquired_at=date(2025, 6, 1),
        purchase_price=Decimal("3000000"),
        exit_reason="otro",
        exited_at=date(2026, 5, 1),
        health_before_exit="enfermo",
    )
    return tenant, user, sold, other


def _codes(tenant, user, query):
    return {a.code for a in get_filtered_animals(tenant, QueryDict(query), user)}


def test_filters_by_acquisition_and_exit_dates(herd):
    tenant, user, _, _ = herd
    assert _codes(tenant, user, "acquired_at_min=2025-01-01") == {"BOV-002"}
    assert _codes(tenant, user, "exited_at_max=2026-04-01") == {"BOV-001"}


def test_filters_by_sale_value_and_exit_reason(herd):
    tenant, user, _, _ = herd
    assert _codes(tenant, user, "sale_value_min=1000000") == {"BOV-001"}
    assert _codes(tenant, user, "exit_reason=otro") == {"BOV-002"}


def test_orders_by_sale_value_and_exit_reason(herd):
    tenant, user, _, _ = herd
    by_reason = [
        a.code for a in get_filtered_animals(tenant, QueryDict("ordering=exit_reason"), user)
    ]
    assert by_reason == ["BOV-002", "BOV-001"]
    get_filtered_animals(tenant, QueryDict("ordering=-sale_value"), user)


def test_refuses_a_malformed_date_or_number(herd):
    tenant, user, _, _ = herd
    with pytest.raises(ValidationError):
        list(get_filtered_animals(tenant, QueryDict("acquired_at_min=01/02/2025"), user))
    with pytest.raises(ValidationError):
        list(get_filtered_animals(tenant, QueryDict("sale_value_max=mucho"), user))


def test_filters_by_sex_health_before_exit_and_purchase_price_alias(herd):
    tenant, user, _, _ = herd
    assert _codes(tenant, user, "sex=macho") == {"BOV-002"}
    assert _codes(tenant, user, "health_before_exit=sano") == {"BOV-001"}
    assert _codes(tenant, user, "purchase_price_min=2000000") == {"BOV-002"}
    assert _codes(tenant, user, "purchase_price_max=1500000") == {"BOV-001"}


def test_orders_by_sex_breed_location_and_health_before_exit(herd):
    tenant, user, _, _ = herd
    for field in ("sex", "-sex", "breed", "-breed", "location", "-location", "health_before_exit"):
        rows = list(get_filtered_animals(tenant, QueryDict(f"ordering={field}"), user))
        assert len(rows) == 2


def test_filters_by_multiple_mothers(herd):
    tenant, user, m1, m2 = herd
    c1 = Animal.objects.create(
        tenant=tenant,
        code="BOV-003",
        name="Cría 1",
        type="bovino",
        breed="Holstein",
        sex="hembra",
        mother=m1,
        birth_date=date(2025, 1, 1),
        health_status="sano",
        purchase_price=Decimal("0"),
        weight_kg=Decimal("50"),
        location="Potrero 1",
    )
    c2 = Animal.objects.create(
        tenant=tenant,
        code="BOV-004",
        name="Cría 2",
        type="bovino",
        breed="Holstein",
        sex="hembra",
        mother=m2,
        birth_date=date(2025, 2, 1),
        health_status="sano",
        purchase_price=Decimal("0"),
        weight_kg=Decimal("50"),
        location="Potrero 1",
    )
    assert _codes(tenant, user, f"mother={m1.name}&mother={m2.name}") == {c1.code, c2.code}
