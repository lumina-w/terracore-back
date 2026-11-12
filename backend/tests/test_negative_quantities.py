"""Quantities and values that cannot be negative (or zero) are rejected on every write path.

Animal weight, production batch quantity, loss quantity and value, and purchase line
quantity and unit cost used to be stored as-is, so a typo like "-5" produced a -5 kg
animal or a purchase with a negative total. The rule lives in the serializers, so it
covers REST create/update, CSV import and the `/sync/` push alike.
"""

import uuid

import pytest

from finance.models import LossRecord, Purchase
from production.models import ProductionBatch

ANIMALS_URL = "/api/v1/animals/"
BATCHES_URL = "/api/v1/production/batches/"
LOSSES_URL = "/api/v1/finance/losses/"
PURCHASES_URL = "/api/v1/finance/purchases/"
SUPPLIERS_URL = "/api/v1/finance/suppliers/"
SYNC_URL = "/api/v1/sync/"


def _animal(**overrides):
    payload = {
        "code": f"A-{uuid.uuid4().hex[:6]}",
        "name": "Lola",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2024-01-10",
        "weight_kg": "420.50",
        "location": "Potrero 1",
        "purchase_price": "2500000",
    }
    payload.update(overrides)
    return payload


def _batch(**overrides):
    payload = {"date": "2026-05-03", "product_type": "leche", "quantity": "100", "unit": "L"}
    payload.update(overrides)
    return payload


def _loss(**overrides):
    payload = {"cause": "enfermedad", "estimated_value": "300000", "occurred_at": "2026-05-03"}
    payload.update(overrides)
    return payload


@pytest.fixture
def admin_client(users, auth_client):
    admin, _, _ = users
    # Loss records are an Enterprise feature; the other modules work on any plan.
    admin.tenant.plan = "enterprise"
    admin.tenant.save(update_fields=["plan"])
    return auth_client(admin)


@pytest.fixture
def supplier_id(admin_client):
    resp = admin_client.post(SUPPLIERS_URL, {"name": "Agro"}, format="json")
    assert resp.status_code == 201, resp.content
    return resp.json()["id"]


def _purchase(supplier, item):
    return {"supplier": supplier, "date": "2026-05-03", "items": [{"description": "Sal", **item}]}


# ── Animals ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("weight", ["-5", "0"])
def test_animal_create_rejects_non_positive_weight(admin_client, weight):
    resp = admin_client.post(ANIMALS_URL, _animal(weight_kg=weight), format="json")

    assert resp.status_code == 400
    assert resp.json()["errors"]["weight_kg"] == ["El peso debe ser mayor que 0."]


def test_animal_update_rejects_negative_weight(admin_client):
    created = admin_client.post(ANIMALS_URL, _animal(), format="json").json()

    resp = admin_client.patch(f"{ANIMALS_URL}{created['id']}/", {"weight_kg": "-1"}, format="json")

    assert resp.status_code == 400
    assert "weight_kg" in resp.json()["errors"]
    assert admin_client.get(f"{ANIMALS_URL}{created['id']}/").json()["weight_kg"] == "420.50"


def test_animal_positive_weight_is_accepted(admin_client):
    resp = admin_client.post(ANIMALS_URL, _animal(weight_kg="0.5"), format="json")

    assert resp.status_code == 201
    assert resp.json()["weight_kg"] == "0.50"


def test_sync_push_rejects_negative_animal_weight(admin_client):
    record = {**_animal(weight_kg="-5"), "id": str(uuid.uuid4()), "acquired_at": "2024-01-10"}

    resp = admin_client.post(SYNC_URL, {"animals": [record]}, format="json")

    assert resp.status_code == 200
    rejected = next(r for r in resp.json()["rejected"] if r["id"] == record["id"])
    assert "weight_kg" in rejected["errors"]


# ── Production batches ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("quantity", ["-1", "0"])
def test_batch_create_rejects_non_positive_quantity(admin_client, quantity):
    resp = admin_client.post(BATCHES_URL, _batch(quantity=quantity), format="json")

    assert resp.status_code == 400
    assert resp.json()["errors"]["quantity"] == ["La cantidad debe ser mayor que 0."]
    assert not ProductionBatch.objects.exists()


def test_batch_update_rejects_negative_quantity(admin_client):
    created = admin_client.post(BATCHES_URL, _batch(), format="json").json()

    resp = admin_client.patch(f"{BATCHES_URL}{created['id']}/", {"quantity": "-3"}, format="json")

    assert resp.status_code == 400
    assert "quantity" in resp.json()["errors"]


# ── Losses ──────────────────────────────────────────────────────────────────────


def test_loss_rejects_negative_estimated_value(admin_client):
    resp = admin_client.post(LOSSES_URL, _loss(estimated_value="-1"), format="json")

    assert resp.status_code == 400
    assert resp.json()["errors"]["estimated_value"] == ["El valor estimado no puede ser negativo."]
    assert not LossRecord.objects.exists()


@pytest.mark.parametrize("quantity", ["-2", "0"])
def test_loss_rejects_non_positive_quantity(admin_client, quantity):
    resp = admin_client.post(LOSSES_URL, _loss(quantity=quantity), format="json")

    assert resp.status_code == 400
    assert resp.json()["errors"]["quantity"] == ["La cantidad debe ser mayor que 0."]


def test_loss_with_zero_value_is_accepted(admin_client):
    resp = admin_client.post(LOSSES_URL, _loss(estimated_value="0"), format="json")

    assert resp.status_code == 201


# ── Purchases ───────────────────────────────────────────────────────────────────


def test_purchase_rejects_negative_unit_cost(admin_client, supplier_id):
    payload = _purchase(supplier_id, {"quantity": "1", "unit_cost": "-5"})

    resp = admin_client.post(PURCHASES_URL, payload, format="json")

    assert resp.status_code == 400
    assert resp.json()["errors"]["items"] == {
        "0": {"unit_cost": ["El costo unitario no puede ser negativo."]}
    }
    assert not Purchase.objects.exists()


@pytest.mark.parametrize("quantity", ["-2", "0"])
def test_purchase_rejects_non_positive_item_quantity(admin_client, supplier_id, quantity):
    payload = _purchase(supplier_id, {"quantity": quantity, "unit_cost": "5"})

    resp = admin_client.post(PURCHASES_URL, payload, format="json")

    assert resp.status_code == 400
    assert resp.json()["errors"]["items"] == {
        "0": {"quantity": ["La cantidad debe ser mayor que 0."]}
    }


def test_purchase_with_free_item_is_accepted(admin_client, supplier_id):
    payload = _purchase(supplier_id, {"quantity": "2", "unit_cost": "0"})

    resp = admin_client.post(PURCHASES_URL, payload, format="json")

    assert resp.status_code == 201
    assert resp.json()["total_amount"] == "0.00"
