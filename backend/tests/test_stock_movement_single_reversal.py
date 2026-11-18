"""A stock movement can be reversed only once.

`POST /inventory/movements/{id}/reverse/` used to create a new opposite movement on
every call, so reversing the same entry twice moved the stock twice. The reversal now
points at the movement it undoes (`StockMovement.reverses`, one-to-one): a second
reversal is a 400, and so is deleting a movement whose reversal already undid it.
"""

import importlib
from datetime import timedelta
from decimal import Decimal

import pytest
from django.apps import apps

from accounts.models import User
from core.models import Tenant
from inventory.models import StockMovement, Supply

MOVEMENTS_URL = "/api/v1/inventory/movements/"
ALREADY_REVERSED = "Este movimiento ya fue invertido. No puedes invertirlo de nuevo."
DELETE_REVERSED = (
    "No puedes eliminar un movimiento que ya fue invertido. Elimina primero su inversión."
)


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="Finca Reversa", plan="profesional")
    admin = User.objects.create_user(
        email="admin@reversa.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    supply = Supply.objects.create(
        tenant=tenant, name="Sal", category="suplementos", quantity=100, min_quantity=0, unit="kg"
    )
    return tenant, admin, supply


def _movement(tenant, supply, user, tipo="entrada", cantidad=Decimal("5")):
    before = supply.quantity
    after = before + cantidad if tipo == "entrada" else before - cantidad
    Supply.objects.filter(pk=supply.pk).update(quantity=after)
    return StockMovement.objects.create(
        tenant=tenant,
        supply=supply,
        user=user,
        tipo=tipo,
        cantidad=cantidad,
        cantidad_anterior=before,
        cantidad_nueva=after,
        reason=StockMovement.StockReason.AJUSTE_MANUAL,
    )


def _stock(supply):
    supply.refresh_from_db()
    return supply.quantity


@pytest.mark.parametrize(
    "tipo, after_reverse", [("entrada", Decimal("100")), ("salida", Decimal("100"))]
)
def test_second_reversal_is_rejected_and_stock_moves_once(farm, auth_client, tipo, after_reverse):
    tenant, admin, supply = farm
    movement = _movement(tenant, supply, admin, tipo=tipo)
    client = auth_client(admin)

    first = client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")
    second = client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")

    assert first.status_code == 201
    assert first.json()["reverses"] == str(movement.pk)
    assert second.status_code == 400
    assert second.json()["detail"] == ALREADY_REVERSED
    assert _stock(supply) == after_reverse
    assert StockMovement.objects.filter(reverses=movement).count() == 1


def test_movement_list_flags_the_reversed_movement(farm, auth_client):
    tenant, admin, supply = farm
    movement = _movement(tenant, supply, admin)
    client = auth_client(admin)
    reversal_id = client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/").json()["id"]

    rows = client.get(MOVEMENTS_URL).json()
    rows = rows["results"] if isinstance(rows, dict) else rows
    by_id = {row["id"]: row for row in rows}

    assert by_id[str(movement.pk)]["is_reversed"] is True
    assert by_id[str(movement.pk)]["reverses"] is None
    assert by_id[reversal_id]["is_reversed"] is False
    assert by_id[reversal_id]["reverses"] == str(movement.pk)


def test_deleting_a_reversed_movement_is_rejected(farm, auth_client):
    tenant, admin, supply = farm
    movement = _movement(tenant, supply, admin)
    client = auth_client(admin)
    client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")

    resp = client.delete(f"{MOVEMENTS_URL}{movement.pk}/")

    assert resp.status_code == 400
    assert resp.json()["detail"] == DELETE_REVERSED
    assert StockMovement.objects.filter(pk=movement.pk).exists()
    assert _stock(supply) == Decimal("100")


def test_deleting_the_reversal_allows_reversing_again(farm, auth_client):
    tenant, admin, supply = farm
    movement = _movement(tenant, supply, admin)
    client = auth_client(admin)
    reversal_id = client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/").json()["id"]

    deleted = client.delete(f"{MOVEMENTS_URL}{reversal_id}/")
    again = client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/")

    assert deleted.status_code == 204
    assert again.status_code == 201
    assert _stock(supply) == Decimal("100")


def test_reversal_can_itself_be_reversed_once(farm, auth_client):
    tenant, admin, supply = farm
    movement = _movement(tenant, supply, admin)
    client = auth_client(admin)
    reversal_id = client.post(f"{MOVEMENTS_URL}{movement.pk}/reverse/").json()["id"]

    first = client.post(f"{MOVEMENTS_URL}{reversal_id}/reverse/")
    second = client.post(f"{MOVEMENTS_URL}{reversal_id}/reverse/")

    assert first.status_code == 201
    assert second.status_code == 400
    assert _stock(supply) == Decimal("105")


def test_migration_links_existing_reversals_by_their_note(farm):
    tenant, admin, supply = farm
    original = _movement(tenant, supply, admin)
    unrelated = _movement(tenant, supply, admin)
    first = _movement(tenant, supply, admin, tipo="salida")
    duplicate = _movement(tenant, supply, admin, tipo="salida")
    garbage = _movement(tenant, supply, admin, tipo="salida")
    StockMovement.objects.filter(pk__in=[first.pk, duplicate.pk]).update(
        nota=f"Inversión de movimiento {original.pk}"
    )
    StockMovement.objects.filter(pk=duplicate.pk).update(
        created_at=first.created_at + timedelta(seconds=1)
    )
    StockMovement.objects.filter(pk=garbage.pk).update(nota="Inversión de movimiento no-es-un-id")
    migration = importlib.import_module("inventory.migrations.0023_stockmovement_reverses")

    migration.link_existing_reversals(apps, None)

    linked = StockMovement.objects.filter(reverses__isnull=False)
    assert list(linked.values_list("pk", "reverses_id")) == [(first.pk, original.pk)]
    assert not StockMovement.objects.filter(reverses=unrelated).exists()
