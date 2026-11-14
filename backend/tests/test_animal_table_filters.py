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
        return Animal.objects.create(
            tenant=tenant,
            code=code,
            name=code,
            type="bovino",
            breed="Holstein",
            sex="hembra",
            birth_date=date(2023, 1, 1),
            health_status="sano",
            purchase_price=Decimal("0"),
            weight_kg=Decimal("300"),
            location="Potrero 1",
            **extra,
        )

    sold = animal(
        "BOV-001",
        acquired_at=date(2024, 1, 1),
        exit_reason="venta",
        exited_at=date(2026, 3, 1),
        sale_value=Decimal("2000000"),
    )
    other = animal(
        "BOV-002", acquired_at=date(2025, 6, 1), exit_reason="otro", exited_at=date(2026, 5, 1)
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
