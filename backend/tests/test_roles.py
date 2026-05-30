"""Role permissions: readonly can read, operator can write but not delete, admin has full access."""

from datetime import date
from decimal import Decimal

import pytest
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch
from rest_framework.test import APIClient

ANIMALS_URL = "/api/v1/animales/"
SUPPLIES_URL = "/api/v1/inventario/insumos/"
TOOLS_URL = "/api/v1/inventario/herramientas/"
BATCHES_URL = "/api/v1/produccion/lotes/"
VACCINES_URL = "/api/v1/salud/registros-vacunacion/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _make_animal(tenant, code, name=None, **kwargs):
    defaults = {
        "name": name or code,
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": date(2020, 1, 15),
        "weight_kg": Decimal("500.00"),
        "location": "establo_norte",
        "purchase_price": Decimal("2000000.00"),
    }
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, code=code, **defaults)


def _animal_payload(code="X1"):
    return {
        "code": code,
        "name": "Test Animal",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2020-01-15",
        "weight_kg": "500.00",
        "location": "establo_norte",
        "purchase_price": "2000000.00",
    }


def _supply_payload(name="Sup1"):
    return {"name": name, "category": "alimento", "quantity": 10, "unit": "kg"}


def _tool_payload(name="Tool1"):
    return {"name": name}


def _batch_payload():
    return {
        "date": str(date.today()),
        "product_type": "leche",
        "quantity": 100,
        "unit": "L",
    }


def _vaccine_payload(animal_id):
    return {
        "animal": str(animal_id),
        "vaccine_name": "VacTest",
        "applied_at": str(date.today()),
        "expires_at": str(date.today()),
    }


# ── Animals ───────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAnimalReadonlyRole:
    def test_get_200(self, users):
        _, _, ro = users
        assert _client(ro).get(ANIMALS_URL).status_code == 200

    def test_post_403(self, users):
        _, _, ro = users
        assert _client(ro).post(ANIMALS_URL, _animal_payload()).status_code == 403

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, _, ro = users
        animal = _make_animal(ta, "RD1", name="Del")
        assert _client(ro).delete(f"{ANIMALS_URL}{animal.pk}/").status_code == 403


@pytest.mark.django_db
class TestAnimalOperatorRole:
    def test_get_200(self, users):
        _, op, _ = users
        assert _client(op).get(ANIMALS_URL).status_code == 200

    def test_post_201(self, users):
        _, op, _ = users
        assert _client(op).post(ANIMALS_URL, _animal_payload("OP1")).status_code == 201

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, op, _ = users
        animal = _make_animal(ta, "OD1", name="Del")
        assert _client(op).delete(f"{ANIMALS_URL}{animal.pk}/").status_code == 403


@pytest.mark.django_db
class TestAnimalAdminRole:
    def test_get_200(self, users):
        adm, _, _ = users
        assert _client(adm).get(ANIMALS_URL).status_code == 200

    def test_post_201(self, users):
        adm, _, _ = users
        assert (
            _client(adm).post(ANIMALS_URL, _animal_payload("ADM1")).status_code == 201
        )

    def test_delete_204(self, users, two_tenants):
        ta, _ = two_tenants
        adm, _, _ = users
        animal = _make_animal(ta, "AD1", name="Del")
        assert _client(adm).delete(f"{ANIMALS_URL}{animal.pk}/").status_code == 204


# ── Supplies ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSupplyReadonlyRole:
    def test_get_200(self, users):
        _, _, ro = users
        assert _client(ro).get(SUPPLIES_URL).status_code == 200

    def test_post_403(self, users):
        _, _, ro = users
        assert _client(ro).post(SUPPLIES_URL, _supply_payload()).status_code == 403

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, _, ro = users
        supply = Supply.objects.create(
            tenant=ta, name="S1", category="alimento", quantity=5, unit="kg"
        )
        assert _client(ro).delete(f"{SUPPLIES_URL}{supply.pk}/").status_code == 403


@pytest.mark.django_db
class TestSupplyOperatorRole:
    def test_get_200(self, users):
        _, op, _ = users
        assert _client(op).get(SUPPLIES_URL).status_code == 200

    def test_post_201(self, users):
        _, op, _ = users
        assert (
            _client(op).post(SUPPLIES_URL, _supply_payload("SupOp1")).status_code == 201
        )

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, op, _ = users
        supply = Supply.objects.create(
            tenant=ta, name="S2", category="alimento", quantity=5, unit="kg"
        )
        assert _client(op).delete(f"{SUPPLIES_URL}{supply.pk}/").status_code == 403


@pytest.mark.django_db
class TestSupplyAdminRole:
    def test_get_200(self, users):
        adm, _, _ = users
        assert _client(adm).get(SUPPLIES_URL).status_code == 200

    def test_post_201(self, users):
        adm, _, _ = users
        assert (
            _client(adm).post(SUPPLIES_URL, _supply_payload("SupAdm1")).status_code
            == 201
        )

    def test_delete_204(self, users, two_tenants):
        ta, _ = two_tenants
        adm, _, _ = users
        supply = Supply.objects.create(
            tenant=ta, name="S3", category="alimento", quantity=5, unit="kg"
        )
        assert _client(adm).delete(f"{SUPPLIES_URL}{supply.pk}/").status_code == 204


# ── Tools ─────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestToolReadonlyRole:
    def test_get_200(self, users):
        _, _, ro = users
        assert _client(ro).get(TOOLS_URL).status_code == 200

    def test_post_403(self, users):
        _, _, ro = users
        assert _client(ro).post(TOOLS_URL, _tool_payload()).status_code == 403

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, _, ro = users
        tool = Tool.objects.create(tenant=ta, name="T1")
        assert _client(ro).delete(f"{TOOLS_URL}{tool.pk}/").status_code == 403


@pytest.mark.django_db
class TestToolOperatorRole:
    def test_get_200(self, users):
        _, op, _ = users
        assert _client(op).get(TOOLS_URL).status_code == 200

    def test_post_201(self, users):
        _, op, _ = users
        assert _client(op).post(TOOLS_URL, _tool_payload("ToolOp1")).status_code == 201

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, op, _ = users
        tool = Tool.objects.create(tenant=ta, name="T2")
        assert _client(op).delete(f"{TOOLS_URL}{tool.pk}/").status_code == 403


@pytest.mark.django_db
class TestToolAdminRole:
    def test_get_200(self, users):
        adm, _, _ = users
        assert _client(adm).get(TOOLS_URL).status_code == 200

    def test_post_201(self, users):
        adm, _, _ = users
        assert (
            _client(adm).post(TOOLS_URL, _tool_payload("ToolAdm1")).status_code == 201
        )

    def test_delete_204(self, users, two_tenants):
        ta, _ = two_tenants
        adm, _, _ = users
        tool = Tool.objects.create(tenant=ta, name="T3")
        assert _client(adm).delete(f"{TOOLS_URL}{tool.pk}/").status_code == 204


# ── Production batches ────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestBatchReadonlyRole:
    def test_get_200(self, users):
        _, _, ro = users
        assert _client(ro).get(BATCHES_URL).status_code == 200

    def test_post_403(self, users):
        _, _, ro = users
        assert _client(ro).post(BATCHES_URL, _batch_payload()).status_code == 403

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, _, ro = users
        batch = ProductionBatch.objects.create(
            tenant=ta,
            date=date.today(),
            product_type="leche",
            quantity=100,
            unit="L",
        )
        assert _client(ro).delete(f"{BATCHES_URL}{batch.pk}/").status_code == 403


@pytest.mark.django_db
class TestBatchOperatorRole:
    def test_get_200(self, users):
        _, op, _ = users
        assert _client(op).get(BATCHES_URL).status_code == 200

    def test_post_201(self, users):
        _, op, _ = users
        assert _client(op).post(BATCHES_URL, _batch_payload()).status_code == 201

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, op, _ = users
        batch = ProductionBatch.objects.create(
            tenant=ta,
            date=date.today(),
            product_type="leche",
            quantity=100,
            unit="L",
        )
        assert _client(op).delete(f"{BATCHES_URL}{batch.pk}/").status_code == 403


@pytest.mark.django_db
class TestBatchAdminRole:
    def test_get_200(self, users):
        adm, _, _ = users
        assert _client(adm).get(BATCHES_URL).status_code == 200

    def test_post_201(self, users):
        adm, _, _ = users
        assert _client(adm).post(BATCHES_URL, _batch_payload()).status_code == 201

    def test_delete_204(self, users, two_tenants):
        ta, _ = two_tenants
        adm, _, _ = users
        batch = ProductionBatch.objects.create(
            tenant=ta,
            date=date.today(),
            product_type="leche",
            quantity=100,
            unit="L",
        )
        assert _client(adm).delete(f"{BATCHES_URL}{batch.pk}/").status_code == 204


# ── Vaccines ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestVaccineReadonlyRole:
    def test_get_200(self, users):
        _, _, ro = users
        assert _client(ro).get(VACCINES_URL).status_code == 200

    def test_post_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, _, ro = users
        animal = _make_animal(ta, "VA1")
        assert (
            _client(ro).post(VACCINES_URL, _vaccine_payload(animal.pk)).status_code
            == 403
        )

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, _, ro = users
        animal = _make_animal(ta, "VD1")
        vac = VaccineRecord.objects.create(
            tenant=ta,
            animal=animal,
            vaccine_name="V",
            applied_at=date.today(),
            expires_at=date.today(),
        )
        assert _client(ro).delete(f"{VACCINES_URL}{vac.pk}/").status_code == 403


@pytest.mark.django_db
class TestVaccineOperatorRole:
    def test_get_200(self, users):
        _, op, _ = users
        assert _client(op).get(VACCINES_URL).status_code == 200

    def test_post_201(self, users, two_tenants):
        ta, _ = two_tenants
        _, op, _ = users
        animal = _make_animal(ta, "VA2")
        assert (
            _client(op).post(VACCINES_URL, _vaccine_payload(animal.pk)).status_code
            == 201
        )

    def test_delete_403(self, users, two_tenants):
        ta, _ = two_tenants
        _, op, _ = users
        animal = _make_animal(ta, "VD2")
        vac = VaccineRecord.objects.create(
            tenant=ta,
            animal=animal,
            vaccine_name="V",
            applied_at=date.today(),
            expires_at=date.today(),
        )
        assert _client(op).delete(f"{VACCINES_URL}{vac.pk}/").status_code == 403


@pytest.mark.django_db
class TestVaccineAdminRole:
    def test_get_200(self, users):
        adm, _, _ = users
        assert _client(adm).get(VACCINES_URL).status_code == 200

    def test_post_201(self, users, two_tenants):
        ta, _ = two_tenants
        adm, _, _ = users
        animal = _make_animal(ta, "VA3")
        assert (
            _client(adm).post(VACCINES_URL, _vaccine_payload(animal.pk)).status_code
            == 201
        )

    def test_delete_204(self, users, two_tenants):
        ta, _ = two_tenants
        adm, _, _ = users
        animal = _make_animal(ta, "VD3")
        vac = VaccineRecord.objects.create(
            tenant=ta,
            animal=animal,
            vaccine_name="V",
            applied_at=date.today(),
            expires_at=date.today(),
        )
        assert _client(adm).delete(f"{VACCINES_URL}{vac.pk}/").status_code == 204
