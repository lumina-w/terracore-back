"""Ajustes de stock offline por `/sync/`: se aplica la diferencia real.

El cliente manda la cantidad nueva del insumo. Aplicarla como absoluta pisaba
lo que otro dispositivo había movido mientras tanto: dos dispositivos con 10 en
local, uno suma 5 y otro resta 3, y el servidor terminaba en 7 (o en 15) en vez
de 12. Con `quantity_base` (la cantidad que el cliente conocía antes de su
primer ajuste sin conexión) el servidor suma `quantity - quantity_base` al
stock vigente. Sin `quantity_base` se conserva el comportamiento absoluto de
los clientes anteriores.
"""

import uuid
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import StockMovement, Supply

pytestmark = pytest.mark.django_db

SYNC_URL = "/api/v1/sync/"


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="DeltaFarm", plan=Tenant.Plan.PROFESIONAL)


@pytest.fixture
def admin(tenant):
    return User.objects.create_user(
        email="admin@delta.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def operator(tenant):
    return User.objects.create_user(
        email="operador@delta.co", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )


@pytest.fixture
def sal(tenant):
    return Supply.objects.create(
        tenant=tenant, name="Sal", category="alimento", unit="kg", quantity=Decimal("10")
    )


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _push(user, *records):
    resp = _client(user).post(SYNC_URL, {"supplies": list(records)}, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


def _adjust(supply, base, quantity, version=1, adjustment_id=None):
    """El registro que manda el outbox tras un ajuste offline."""
    return {
        "id": str(supply.pk),
        "name": supply.name,
        "quantity": quantity,
        "quantity_base": base,
        "adjustment_id": adjustment_id or str(uuid.uuid4()),
        "version": version,
    }


def _movements(supply):
    return [
        (m.tipo, m.cantidad, m.cantidad_anterior, m.cantidad_nueva)
        for m in StockMovement.objects.filter(supply=supply).order_by("created_at")
    ]


def test_two_offline_devices_add_up_instead_of_overwriting(admin, operator, sal):
    # Los dos dispositivos bajaron el insumo con 10 y versión 1.
    first = _push(admin, _adjust(sal, "10", "15"))  # +5
    second = _push(operator, _adjust(sal, "10", "7"))  # -3, con versión vieja

    assert first["accepted"] == [str(sal.pk)]
    # El segundo pierde sus campos contra el servidor (conflicto), pero su
    # ajuste de stock se suma y la copia que recibe ya lo trae.
    assert second["accepted"] == []
    assert [c["quantity"] for c in second["conflicts"]] == ["12.000"]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("12")
    assert _movements(sal) == [
        (StockMovement.Tipo.ENTRADA, Decimal("5"), Decimal("10"), Decimal("15")),
        (StockMovement.Tipo.SALIDA, Decimal("3"), Decimal("15"), Decimal("12")),
    ]


def test_offline_adjustment_on_top_of_an_online_one(admin, operator, sal):
    # Online (REST) entran 4: el stock pasa a 14 y la versión a 2.
    resp = _client(admin).post(
        f"/api/v1/inventory/supplies/{sal.pk}/adjust-stock/",
        {"tipo": "entrada", "cantidad": "4"},
        format="json",
    )
    assert resp.status_code in (200, 201), resp.content
    assert resp.json()["supply"]["version"] == 2

    # El operador tenía 10 (versión 1) en local y sacó 3 sin conexión. Su copia
    # es vieja: el resto de sus campos pierde (conflicto), pero el ajuste
    # relativo se suma igual y la copia que recibe ya lo trae.
    data = _push(operator, _adjust(sal, "10", "7"))

    assert data["accepted"] == []
    assert [c["quantity"] for c in data["conflicts"]] == ["11.000"]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("11")
    assert _movements(sal)[-1] == (
        StockMovement.Tipo.SALIDA,
        Decimal("3"),
        Decimal("14"),
        Decimal("11"),
    )


def test_a_retried_push_is_not_applied_twice(admin, sal):
    record = _adjust(sal, "10", "15")

    _push(admin, record)
    # La respuesta se perdió y el cliente reenvía lo mismo (ahora con versión vieja).
    again = _push(admin, record)

    assert again["rejected"] == []
    sal.refresh_from_db()
    assert sal.quantity == Decimal("15")
    assert StockMovement.objects.filter(supply=sal).count() == 1
    movement = StockMovement.objects.get(supply=sal)
    assert str(movement.pk) == record["adjustment_id"]


def test_a_relative_adjustment_that_leaves_negative_stock_is_rejected(admin, operator, sal):
    _push(admin, _adjust(sal, "10", "2"))  # -8, queda en 2

    data = _push(operator, _adjust(sal, "10", "5"))  # -5 sobre 2

    rejected = data["rejected"][0]
    assert rejected["id"] == str(sal.pk)
    assert "quantity" in rejected["errors"]
    assert rejected["record"]["quantity"] == "2.000"
    sal.refresh_from_db()
    assert sal.quantity == Decimal("2")
    assert StockMovement.objects.filter(supply=sal).count() == 1


def test_no_change_against_the_base_moves_nothing(admin, sal):
    Supply.objects.filter(pk=sal.pk).update(quantity=Decimal("20"))

    data = _push(admin, _adjust(sal, "10", "10"))

    assert data["accepted"] == [str(sal.pk)]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("20")
    assert not StockMovement.objects.exists()


def test_old_clients_without_base_keep_the_absolute_behaviour(admin, sal):
    Supply.objects.filter(pk=sal.pk).update(quantity=Decimal("14"))

    data = _push(admin, {"id": str(sal.pk), "quantity": "7", "version": 1})

    assert data["accepted"] == [str(sal.pk)]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("7")
    assert _movements(sal) == [
        (StockMovement.Tipo.SALIDA, Decimal("7"), Decimal("14"), Decimal("7")),
    ]


def test_old_clients_with_a_stale_version_still_get_a_conflict(admin, sal):
    Supply.objects.filter(pk=sal.pk).update(version=2)

    data = _push(admin, {"id": str(sal.pk), "quantity": "7", "version": 1})

    assert [c["id"] for c in data["conflicts"]] == [str(sal.pk)]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("10")
    assert not StockMovement.objects.exists()


@pytest.mark.parametrize(
    "field,value",
    [("quantity_base", "diez"), ("quantity_base", "Infinity"), ("adjustment_id", "x")],
)
def test_malformed_base_or_adjustment_id_is_rejected(admin, sal, field, value):
    record = _adjust(sal, "10", "12")
    record[field] = value

    data = _push(admin, record)

    assert field in data["rejected"][0]["errors"]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("10")


def test_adjustment_id_of_another_supply_is_rejected(admin, tenant, sal):
    other = Supply.objects.create(
        tenant=tenant, name="Urea", category="fertilizante", unit="kg", quantity=Decimal("5")
    )
    record = _adjust(other, "5", "6")
    _push(admin, record)

    data = _push(admin, _adjust(sal, "10", "12", adjustment_id=record["adjustment_id"]))

    assert "adjustment_id" in data["rejected"][0]["errors"]
    sal.refresh_from_db()
    assert sal.quantity == Decimal("10")


def test_stale_deleted_supply_does_not_move_stock(admin, sal):
    sal.soft_delete()

    data = _push(admin, _adjust(sal, "10", "15"))

    assert [c["id"] for c in data["conflicts"]] == [str(sal.pk)]
    assert not StockMovement.objects.exists()
