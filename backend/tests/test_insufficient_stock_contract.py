"""`decrease_supply_stock` sin stock responde con el Caso 3 del contrato.

Lanzaba `ValidationError({"error": ..., "available": ..., "requested": ...})`.
El handler global convertía `error` en `detail`, pero dejaba `available` y
`requested` como errores de campo dentro de `errors` (y como texto), así que el
cliente mostraba "5.0" en lugar del mensaje. Ahora la clave raíz es `detail` y
el contexto va al mismo nivel y con números, como en `decrease-stock`.
"""

from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import transaction
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import StockMovement, Supply
from inventory.services import InsufficientStockError, decrease_supply_stock
from production.models import ProductionBatch

pytestmark = pytest.mark.django_db

BATCHES_URL = "/api/v1/production/batches/"


@pytest.fixture
def world():
    tenant = Tenant.objects.create(name="Finca Stock", plan="enterprise")
    admin = User.objects.create_user(
        email="admin@stock.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    supply = Supply.objects.create(
        tenant=tenant,
        code="IN-1",
        name="Concentrado",
        category="alimento",
        quantity=Decimal("5.00"),
        min_quantity=Decimal("0.00"),
        unit="kg",
    )
    return tenant, admin, supply


def test_the_service_raises_detail_with_numeric_context(world):
    tenant, admin, supply = world

    with pytest.raises(InsufficientStockError) as excinfo, transaction.atomic():
        decrease_supply_stock(tenant, supply, 12, "produccion_registrada", admin)

    detail = excinfo.value.detail
    assert "error" not in detail
    assert isinstance(detail["detail"], str) and "Stock insuficiente" in detail["detail"]
    assert detail["available"] == 5.0 and isinstance(detail["available"], float)
    assert detail["requested"] == 12.0 and isinstance(detail["requested"], float)
    assert detail["unit"] == "kg"


def test_batch_create_answers_the_error_contract_when_stock_moved_meanwhile(world):
    """El create valida el stock con la fila sin bloquear y descuenta después con
    `select_for_update`. Si otro movimiento baja el stock en medio, el descuento
    lanza este error: se simula con una instancia vieja del insumo."""
    tenant, admin, supply = world
    stale = Supply.objects.get(pk=supply.pk)
    stale.quantity = Decimal("50.00")
    payload = {
        "date": "2026-05-03",
        "product_type": "leche",
        "quantity": "100.00",
        "unit": "L",
        "supplies_used": [
            {"name": supply.name, "quantity": 12, "unit": "kg", "supply_id": str(supply.id)}
        ],
    }
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin).access_token
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    with patch("production.views.get_consumable_supply", return_value=stale):
        resp = client.post(BATCHES_URL, payload, format="json")

    assert resp.status_code == 400
    body = resp.json()
    assert set(body) == {"detail", "available", "requested", "unit"}
    assert isinstance(body["detail"], str) and "Stock insuficiente" in body["detail"]
    assert body["available"] == 5.0
    assert body["requested"] == 12.0
    assert body["unit"] == "kg"
    supply.refresh_from_db()
    assert supply.quantity == Decimal("5.00")
    assert not StockMovement.objects.filter(supply=supply).exists()
    assert not ProductionBatch.objects.filter(tenant=tenant).exists()


def test_reversing_an_entry_without_stock_answers_the_error_contract(world):
    """`reverse` de una entrada sin stock para sacarla: `available` y `requested`
    salían como texto ("5.0") porque iban dentro de un `ValidationError({...})`."""
    tenant, admin, supply = world
    entry = StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=admin,
        tipo=StockMovement.Tipo.ENTRADA,
        cantidad=Decimal("20.00"),
        cantidad_anterior=Decimal("0.00"),
        cantidad_nueva=Decimal("20.00"),
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
    )
    client = APIClient()
    token = CustomTokenObtainPairSerializer.get_token(admin).access_token
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    resp = client.post(f"/api/v1/inventory/movements/{entry.pk}/reverse/")

    assert resp.status_code == 400
    body = resp.json()
    assert set(body) == {"detail", "available", "requested", "unit"}
    assert isinstance(body["detail"], str) and "Stock insuficiente" in body["detail"]
    assert body["available"] == 5.0 and isinstance(body["available"], float)
    assert body["requested"] == 20.0 and isinstance(body["requested"], float)
    assert body["unit"] == "kg"
    supply.refresh_from_db()
    assert supply.quantity == Decimal("5.00")
    assert StockMovement.objects.filter(supply=supply).count() == 1
