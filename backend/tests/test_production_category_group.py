"""Filtro ?category_group= de producción y la FK opcional al cultivo."""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from crops.models import Crop
from production.models import ProductionBatch

BATCHES_URL = "/api/v1/production/batches/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_user(db):
    tenant = Tenant.objects.create(name="FincaMixta")
    user = User.objects.create_user(
        email="admin@fincamixta.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _batch(tenant, product_type, branch="pecuaria", **kwargs):
    return ProductionBatch.objects.create(
        tenant=tenant,
        date=date(2026, 5, 3),
        product_type=product_type,
        branch=branch,
        quantity=Decimal("10.00"),
        unit="kg",
        **kwargs,
    )


def _codes(response):
    return {b["product_type"] for b in response.data}


def test_no_param_returns_both_branches(tenant_user):
    """El consolidado es el comportamiento histórico y no debe cambiar."""
    tenant, user = tenant_user
    _batch(tenant, "leche")
    _batch(tenant, "cereales", branch="agricola")

    response = _client(user).get(BATCHES_URL)

    assert response.status_code == 200
    assert _codes(response) == {"leche", "cereales"}


def test_ganaderia_is_the_livestock_branch(tenant_user):
    tenant, user = tenant_user
    _batch(tenant, "leche")
    _batch(tenant, "huevos")
    _batch(tenant, "cereales", branch="agricola")

    response = _client(user).get(BATCHES_URL, {"category_group": "ganaderia"})

    assert _codes(response) == {"leche", "huevos"}


def test_cultivos_is_the_crop_branch(tenant_user):
    tenant, user = tenant_user
    _batch(tenant, "cereales", branch="agricola")
    _batch(tenant, "cafe_cacao", branch="agricola")
    _batch(tenant, "leche")

    response = _client(user).get(BATCHES_URL, {"category_group": "cultivos"})

    assert _codes(response) == {"cereales", "cafe_cacao"}


def test_otro_follows_its_own_branch(tenant_user):
    tenant, user = tenant_user
    _batch(tenant, "otro", branch="agricola")

    ganaderia = _client(user).get(BATCHES_URL, {"category_group": "ganaderia"})
    cultivos = _client(user).get(BATCHES_URL, {"category_group": "cultivos"})

    assert _codes(ganaderia) == set()
    assert _codes(cultivos) == {"otro"}


def test_group_combines_with_product_type(tenant_user):
    tenant, user = tenant_user
    _batch(tenant, "leche")
    _batch(tenant, "huevos")

    response = _client(user).get(
        BATCHES_URL, {"category_group": "ganaderia", "product_type": "huevos"}
    )

    assert _codes(response) == {"huevos"}


def test_invalid_group_is_a_400(tenant_user):
    _, user = tenant_user

    response = _client(user).get(BATCHES_URL, {"category_group": "piscicultura"})

    assert response.status_code == 400


# ── FK al cultivo ─────────────────────────────────────────────────────────────


def _crop(tenant, code="CUL-001"):
    return Crop.objects.create(
        tenant=tenant,
        code=code,
        type="frutales",
        area_hectares=Decimal("1.00"),
        planting_date=date(2025, 1, 15),
    )


def test_crop_batch_can_point_at_its_crop(tenant_user):
    tenant, user = tenant_user
    crop = _crop(tenant)

    response = _client(user).post(
        BATCHES_URL,
        {
            "date": "2026-05-03",
            "product_type": "cultivo",
            "quantity": "500.00",
            "unit": "kg",
            "crop": str(crop.id),
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.data["crop"] == crop.id


def test_livestock_batch_cannot_point_at_a_crop(tenant_user):
    tenant, user = tenant_user
    crop = _crop(tenant)

    response = _client(user).post(
        BATCHES_URL,
        {
            "date": "2026-05-03",
            "product_type": "leche",
            "quantity": "100.00",
            "unit": "L",
            "crop": str(crop.id),
        },
        format="json",
    )

    assert response.status_code == 400


def test_crop_of_another_tenant_is_not_reachable(tenant_user):
    _, user = tenant_user
    other = Tenant.objects.create(name="Otra finca")
    foreign_crop = _crop(other, "AJENO-001")

    response = _client(user).post(
        BATCHES_URL,
        {
            "date": "2026-05-03",
            "product_type": "cultivo",
            "quantity": "500.00",
            "unit": "kg",
            "crop": str(foreign_crop.id),
        },
        format="json",
    )

    assert response.status_code == 400


@pytest.mark.no_default_origin
def test_a_crop_batch_needs_its_cycle(tenant_user):
    _, user = tenant_user

    response = _client(user).post(
        BATCHES_URL,
        {
            "date": "2026-05-03",
            "product_type": "cereales",
            "quantity": "500.00",
            "unit": "kg",
        },
        format="json",
    )

    assert response.status_code == 400
    assert "crop" in response.data["errors"]
