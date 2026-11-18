"""Health module: auth, is_expired, is_due_soon, cross-tenant animal, tenant isolation, CRUD, filters."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from health.models import VaccineRecord
from inventory.models import Supply

VACCINES_URL = "/api/v1/health/vaccines/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _vaccine_payload(animal_id, **overrides):
    today = timezone.localdate()
    payload = {
        "animal": str(animal_id),
        "vaccine_name": "VacTest",
        "applied_at": str(today),
        "expires_at": str(today + timedelta(days=90)),
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def tenant_user(db):
    tenant = Tenant.objects.create(name="FarmA")
    user = User.objects.create_user(
        email="admin@farma.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


@pytest.fixture
def other_tenant_user(db):
    tenant = Tenant.objects.create(name="FarmB")
    user = User.objects.create_user(
        email="admin@farmb.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _make_animal(tenant, code, name, **kwargs):
    defaults = {
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": date(2020, 1, 15),
        "weight_kg": Decimal("500.00"),
        "location": "establo_norte",
        "purchase_price": Decimal("2000000.00"),
    }
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, code=code, name=name, **defaults)


@pytest.fixture
def animal(tenant_user):
    tenant, _ = tenant_user
    return _make_animal(tenant, "A001", "Vaca1")


@pytest.fixture
def other_animal(other_tenant_user):
    tenant, _ = other_tenant_user
    return _make_animal(tenant, "B001", "Vaca2")


def _make_record(tenant, animal, expires_at):
    today = timezone.localdate()
    return VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name="VacTest",
        applied_at=today,
        expires_at=expires_at,
    )


# ── Authentication ─────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAuthentication:
    def test_unauthenticated_get_returns_401(self):
        assert APIClient().get(VACCINES_URL).status_code == 401

    def test_unauthenticated_post_returns_401(self, animal):
        payload = _vaccine_payload(animal.id)
        assert APIClient().post(VACCINES_URL, payload, format="json").status_code == 401


# ── is_expired property ────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestIsExpired:
    def test_true_when_expires_yesterday(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate() - timedelta(days=1))
        assert record.is_expired is True

    def test_false_when_expires_today(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate())
        assert record.is_expired is False

    def test_false_when_expires_in_future(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate() + timedelta(days=30))
        assert record.is_expired is False

    def test_serialized_in_api_response(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        today = timezone.localdate()
        # La próxima dosis no puede ser anterior a la aplicación: se aplicó antes.
        payload = _vaccine_payload(
            animal.id,
            applied_at=str(today - timedelta(days=30)),
            expires_at=str(today - timedelta(days=1)),
        )
        create = c.post(VACCINES_URL, payload, format="json")
        resp = c.get(f"{VACCINES_URL}{create.data['id']}/")
        assert resp.data["is_expired"] is True


# ── is_due_soon property ───────────────────────────────────────────────────────


@pytest.mark.django_db
class TestIsDueSoon:
    def test_true_when_expires_today(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate())
        assert record.is_due_soon is True

    def test_true_when_expires_within_30_days(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate() + timedelta(days=15))
        assert record.is_due_soon is True

    def test_true_when_expires_exactly_30_days(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate() + timedelta(days=30))
        assert record.is_due_soon is True

    def test_false_when_expired_yesterday(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate() - timedelta(days=1))
        assert record.is_due_soon is False

    def test_false_when_expires_31_days(self, tenant_user, animal):
        tenant, _ = tenant_user
        record = _make_record(tenant, animal, timezone.localdate() + timedelta(days=31))
        assert record.is_due_soon is False

    def test_serialized_in_api_response(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        today = timezone.localdate()
        payload = _vaccine_payload(animal.id, expires_at=str(today + timedelta(days=10)))
        create = c.post(VACCINES_URL, payload, format="json")
        resp = c.get(f"{VACCINES_URL}{create.data['id']}/")
        assert resp.data["is_due_soon"] is True


# ── Cross-tenant animal validation ─────────────────────────────────────────────


@pytest.mark.django_db
class TestCrossTenantAnimalValidation:
    def test_animal_from_other_tenant_returns_400(self, tenant_user, other_animal):
        _, user = tenant_user
        payload = _vaccine_payload(other_animal.id)
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400

    def test_error_message_does_not_leak_tenant_info(self, tenant_user, other_animal):
        _, user = tenant_user
        payload = _vaccine_payload(other_animal.id)
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400
        assert "tenant" not in str(resp.data).lower() or "no pertenece" in str(resp.data)

    def test_own_tenant_animal_returns_201(self, tenant_user, animal):
        _, user = tenant_user
        resp = _client(user).post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        assert resp.status_code == 201


# ── Tenant isolation ───────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestTenantIsolation:
    def test_list_excludes_other_tenant_records(
        self, tenant_user, other_tenant_user, animal, other_animal
    ):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        _client(user_a).post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        resp = _client(user_b).get(VACCINES_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 0

    def test_retrieve_other_tenant_record_returns_404(
        self, tenant_user, other_tenant_user, animal, other_animal
    ):
        _, user_a = tenant_user
        _, user_b = other_tenant_user
        create = _client(user_a).post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        resp = _client(user_b).get(f"{VACCINES_URL}{create.data['id']}/")
        assert resp.status_code == 404


# ── CRUD ───────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestCRUD:
    def test_create_returns_201(self, tenant_user, animal):
        _, user = tenant_user
        resp = _client(user).post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        assert resp.status_code == 201
        assert "id" in resp.data

    def test_list_returns_own_records(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        c.post(VACCINES_URL, _vaccine_payload(animal.id, vaccine_name="Vac1"), format="json")
        c.post(VACCINES_URL, _vaccine_payload(animal.id, vaccine_name="Vac2"), format="json")
        resp = c.get(VACCINES_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 2

    def test_retrieve_returns_200(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        create = c.post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        resp = c.get(f"{VACCINES_URL}{create.data['id']}/")
        assert resp.status_code == 200
        assert resp.data["id"] == create.data["id"]

    def test_partial_update_result(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        create = c.post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        resp = c.patch(f"{VACCINES_URL}{create.data['id']}/", {"result": "exitoso"}, format="json")
        assert resp.status_code == 200
        assert resp.data["result"] == "exitoso"

    def test_delete_returns_204(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        create = c.post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        resp = c.delete(f"{VACCINES_URL}{create.data['id']}/")
        assert resp.status_code == 204


# ── Filters ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestFilters:
    def test_filter_expired_true(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        today = timezone.localdate()
        expired = c.post(
            VACCINES_URL,
            _vaccine_payload(
                animal.id,
                applied_at=str(today - timedelta(days=30)),
                expires_at=str(today - timedelta(days=1)),
            ),
            format="json",
        )
        upcoming = c.post(
            VACCINES_URL,
            _vaccine_payload(
                animal.id, vaccine_name="OtraVacuna", expires_at=str(today + timedelta(days=60))
            ),
            format="json",
        )
        assert expired.status_code == upcoming.status_code == 201, (expired.data, upcoming.data)
        resp = c.get(VACCINES_URL, {"expired": "true"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["is_expired"] is True

    def test_filter_due_soon_true(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        today = timezone.localdate()
        c.post(
            VACCINES_URL,
            _vaccine_payload(animal.id, expires_at=str(today + timedelta(days=10))),
            format="json",
        )
        c.post(
            VACCINES_URL,
            _vaccine_payload(animal.id, expires_at=str(today + timedelta(days=60))),
            format="json",
        )
        resp = c.get(VACCINES_URL, {"due_soon": "true"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["is_due_soon"] is True

    def test_filter_by_animal_id(self, tenant_user, animal):
        _, user = tenant_user
        tenant, _ = tenant_user
        animal2 = _make_animal(tenant, "A002", "Vaca2")
        c = _client(user)
        c.post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        c.post(VACCINES_URL, _vaccine_payload(animal2.id), format="json")
        resp = c.get(VACCINES_URL, {"animal_id": str(animal.id)})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert str(resp.data[0]["animal"]) == str(animal.id)

    def test_filter_invalid_animal_id_uuid_returns_400(self, tenant_user):
        _, user = tenant_user
        resp = _client(user).get(VACCINES_URL, {"animal_id": "not-a-uuid"})
        assert resp.status_code == 400


# ── Cross-tenant animal validation on update ───────────────────────────────────


@pytest.mark.django_db
class TestCrossTenantAnimalOnUpdate:
    """
    validate_animal is a DRF field-level validator — runs whenever `animal`
    is present in the payload, including PUT and PATCH.
    PrimaryKeyRelatedField resolves Animal.objects.all() (no tenant filter),
    so validate_animal is the only guard on writes.
    """

    def _create_record(self, user, animal):
        resp = _client(user).post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        assert resp.status_code == 201
        return resp.data["id"]

    def _full_payload(self, animal_id, **overrides):
        today = timezone.localdate()
        payload = {
            "animal": str(animal_id),
            "vaccine_name": "VacUpdate",
            "applied_at": str(today),
            "expires_at": str(today + timedelta(days=90)),
        }
        payload.update(overrides)
        return payload

    def test_put_with_other_tenant_animal_returns_400(self, tenant_user, animal, other_animal):
        _, user = tenant_user
        record_id = self._create_record(user, animal)
        resp = _client(user).put(
            f"{VACCINES_URL}{record_id}/",
            self._full_payload(other_animal.id),
            format="json",
        )
        assert resp.status_code == 400

    def test_patch_with_other_tenant_animal_returns_400(self, tenant_user, animal, other_animal):
        _, user = tenant_user
        record_id = self._create_record(user, animal)
        resp = _client(user).patch(
            f"{VACCINES_URL}{record_id}/",
            {"animal": str(other_animal.id)},
            format="json",
        )
        assert resp.status_code == 400

    def test_put_with_own_tenant_animal_returns_200(self, tenant_user, animal):
        _, user = tenant_user
        record_id = self._create_record(user, animal)
        resp = _client(user).put(
            f"{VACCINES_URL}{record_id}/",
            self._full_payload(animal.id, vaccine_name="Updated"),
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["vaccine_name"] == "Updated"

    def test_patch_without_animal_field_returns_200(self, tenant_user, animal):
        _, user = tenant_user
        record_id = self._create_record(user, animal)
        resp = _client(user).patch(
            f"{VACCINES_URL}{record_id}/",
            {"vaccine_name": "PatchedName"},
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["vaccine_name"] == "PatchedName"
        assert str(resp.data["animal"]) == str(animal.id)

    def test_put_does_not_change_animal_to_other_tenant(self, tenant_user, animal, other_animal):
        _, user = tenant_user
        record_id = self._create_record(user, animal)
        _client(user).put(
            f"{VACCINES_URL}{record_id}/",
            self._full_payload(other_animal.id),
            format="json",
        )
        record = VaccineRecord.objects.get(pk=record_id)
        assert record.animal_id == animal.id


# ── Supply stock decrease ──────────────────────────────────────────────────────


def _make_supply(tenant, name, qty, category="vacuna"):
    return Supply.objects.create(
        tenant=tenant,
        name=name,
        category=category,
        quantity=qty,
        min_quantity=0,
        unit="dosis",
    )


@pytest.mark.django_db
class TestSupplyDecrease:
    def test_vaccine_with_supply_decreases_stock(self, tenant_user, animal):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Vacuna Triple", 10)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="2")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 201
        supply.refresh_from_db()
        assert float(supply.quantity) == 8.0
        assert "supply_decreased" in resp.data
        assert resp.data["supply_decreased"]["remaining"] == 8.0
        assert resp.data["supply_decreased"]["quantity_decreased"] == 2.0

    def test_vaccine_insufficient_stock_returns_400_no_record_created(self, tenant_user, animal):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Vacuna Triple", 1)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="5")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400
        supply.refresh_from_db()
        assert float(supply.quantity) == 1.0
        assert VaccineRecord.objects.count() == 0

    def test_vaccine_atomic_rollback_on_insufficient_stock(self, tenant_user, animal):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Vacuna Triple", 0)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="1")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400
        assert VaccineRecord.objects.count() == 0
        supply.refresh_from_db()
        assert float(supply.quantity) == 0.0

    def test_vaccine_without_supply_works_as_before(self, tenant_user, animal):
        _, user = tenant_user
        resp = _client(user).post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        assert resp.status_code == 201
        assert "supply_decreased" not in resp.data

    def test_vaccine_supply_from_other_tenant_returns_400(
        self, tenant_user, other_tenant_user, animal
    ):
        tenant_b, _ = other_tenant_user
        supply = _make_supply(tenant_b, "Vacuna Foranea", 10)
        _, user_a = tenant_user
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="1")
        resp = _client(user_a).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400
        assert VaccineRecord.objects.count() == 0

    def test_supply_used_stored_on_record(self, tenant_user, animal):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Vacuna Triple", 5)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="1")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 201
        record = VaccineRecord.objects.get(pk=resp.data["id"])
        assert str(record.supply_used_id) == str(supply.id)

    def test_quantity_used_without_supply_returns_400(self, tenant_user, animal):
        _, user = tenant_user
        payload = _vaccine_payload(animal.id, quantity_used="2")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400


# ── Bulk import: gate de plan explícito ─────────────────────────────────────────


@pytest.mark.django_db
class TestBulkImportPlanGate:
    """El import de historiales volvió, pero declarando su gate de plan.

    El commit que lo eliminó (0db3bb8) no lo hizo porque importar historiales
    estuviera mal, sino porque el `@action` pisaba `permission_classes` y se
    quedaba sin gate de plan: un bypass, no una decisión de producto. Ahora el
    action nombra `IsSemillaOrAbove` explícitamente, así que el gate no puede
    volver a caerse por herencia. El resto de la mecánica (por filas, admin y
    plantilla) vive en tests/test_vaccine_import.py.
    """

    def test_import_declares_its_plan_permission(self, tenant_user, animal):
        from core.permissions import IsSemillaOrAbove
        from health.views import VaccineRecordViewSet

        action_perms = VaccineRecordViewSet.bulk_import.kwargs["permission_classes"]
        assert IsSemillaOrAbove in action_perms

    def test_import_creates_records(self, tenant_user, animal):
        _, user = tenant_user
        payload = {"records": [_vaccine_payload(animal.id)]}
        resp = _client(user).post(f"{VACCINES_URL}import/", payload, format="json")
        assert resp.status_code == 201
        assert VaccineRecord.objects.count() == 1


# ── treatment_cost ─────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestTreatmentCost:
    """Finanzas suma `treatment_cost` como gasto de salud: REST no puede descartarlo."""

    def test_create_stores_and_returns_the_cost(self, tenant_user, animal):
        _, user = tenant_user
        payload = _vaccine_payload(animal.id, treatment_cost="25000")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["treatment_cost"] == "25000.00"
        record = VaccineRecord.objects.get(pk=resp.data["id"])
        assert record.treatment_cost == Decimal("25000.00")

    def test_read_returns_the_cost(self, tenant_user, animal):
        tenant, user = tenant_user
        record = _make_record(tenant, animal, timezone.localdate())
        record.treatment_cost = Decimal("1200.50")
        record.save()
        resp = _client(user).get(f"{VACCINES_URL}{record.id}/")
        assert resp.data["treatment_cost"] == "1200.50"

    def test_patch_updates_the_cost(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        create = c.post(VACCINES_URL, _vaccine_payload(animal.id), format="json")
        assert create.data["treatment_cost"] == "0.00"
        resp = c.patch(
            f"{VACCINES_URL}{create.data['id']}/", {"treatment_cost": "8000"}, format="json"
        )
        assert resp.status_code == 200
        assert VaccineRecord.objects.get(pk=create.data["id"]).treatment_cost == Decimal("8000")

    def test_negative_cost_returns_400(self, tenant_user, animal):
        _, user = tenant_user
        payload = _vaccine_payload(animal.id, treatment_cost="-1")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400
        assert "treatment_cost" in resp.data["errors"]


# ── quantity_used: se guarda, se lee y no se reescribe ─────────────────────────


@pytest.mark.django_db
class TestQuantityUsed:
    def test_create_stores_and_returns_quantity_used(self, tenant_user, animal):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Ivermectina", 10)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="2")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["quantity_used"] == "2.000"
        record = VaccineRecord.objects.get(pk=resp.data["id"])
        assert record.quantity_used == Decimal("2.00")

    def test_list_and_retrieve_return_quantity_used(self, tenant_user, animal):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Ivermectina", 10)
        c = _client(user)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="3")
        record_id = c.post(VACCINES_URL, payload, format="json").data["id"]
        assert c.get(f"{VACCINES_URL}{record_id}/").data["quantity_used"] == "3.000"
        assert c.get(VACCINES_URL).data[0]["quantity_used"] == "3.000"

    def test_edit_with_the_values_read_back_does_not_touch_stock(self, tenant_user, animal):
        """El front reenvía supply_used y quantity_used tal como los leyó."""
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Ivermectina", 10)
        c = _client(user)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="2")
        created = c.post(VACCINES_URL, payload, format="json").data
        edit = {**payload, "result": "exitoso", "quantity_used": created["quantity_used"]}
        resp = c.patch(f"{VACCINES_URL}{created['id']}/", edit, format="json")
        assert resp.status_code == 200
        assert resp.data["result"] == "exitoso"
        supply.refresh_from_db()
        assert supply.quantity == Decimal("8.00")

    def test_edit_of_a_record_without_stored_quantity_is_not_blocked(self, tenant_user, animal):
        """Registros creados antes del campo: supply_used sin quantity_used."""
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Ivermectina", 10)
        record = _make_record(tenant, animal, timezone.localdate())
        record.supply_used = supply
        record.save()
        edit = {"supply_used": str(supply.id), "quantity_used": None, "result": "exitoso"}
        resp = _client(user).patch(f"{VACCINES_URL}{record.id}/", edit, format="json")
        assert resp.status_code == 200
        assert resp.data["result"] == "exitoso"

    def test_edit_ignores_a_new_supply_or_quantity(self, tenant_user, animal):
        tenant, user = tenant_user
        supply = _make_supply(tenant, "Ivermectina", 10)
        other = _make_supply(tenant, "Penicilina", 10)
        c = _client(user)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="2")
        record_id = c.post(VACCINES_URL, payload, format="json").data["id"]
        edit = {"supply_used": str(other.id), "quantity_used": "5"}
        resp = c.patch(f"{VACCINES_URL}{record_id}/", edit, format="json")
        assert resp.status_code == 200
        record = VaccineRecord.objects.get(pk=record_id)
        assert record.supply_used_id == supply.id
        assert record.quantity_used == Decimal("2.00")
        supply.refresh_from_db()
        other.refresh_from_db()
        assert supply.quantity == Decimal("8.00")
        assert other.quantity == Decimal("10.00")

    def test_create_leaves_one_stock_movement(self, tenant_user, animal):
        """Es el único descuento: el historial de Movimientos no puede perderlo."""
        from inventory.models import StockMovement

        tenant, user = tenant_user
        supply = _make_supply(tenant, "Ivermectina", 10)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="2")
        assert _client(user).post(VACCINES_URL, payload, format="json").status_code == 201
        movement = StockMovement.objects.get(supply=supply)
        assert movement.tipo == StockMovement.Tipo.SALIDA
        assert movement.reason == StockMovement.StockReason.VACUNA_REGISTRADA
        assert movement.cantidad == Decimal("2.00")
        assert movement.cantidad_anterior == Decimal("10.00")
        assert movement.cantidad_nueva == Decimal("8.00")
        assert movement.user == user

    def test_insufficient_stock_is_a_field_error_on_quantity_used(self, tenant_user, animal):
        from inventory.models import StockMovement

        tenant, user = tenant_user
        supply = _make_supply(tenant, "Ivermectina", 1)
        payload = _vaccine_payload(animal.id, supply_used=str(supply.id), quantity_used="5")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 400
        message = resp.data["errors"]["quantity_used"][0]
        assert message.startswith("Stock insuficiente de 'Ivermectina'")
        assert StockMovement.objects.filter(supply=supply).count() == 0


# ── applied_at: ISO 8601 con el offset real ────────────────────────────────────


@pytest.mark.django_db
class TestAppliedAtFormat:
    """REST y /sync/ emiten la misma hora con el offset de Bogotá, nunca una `Z` falsa."""

    def test_naive_input_comes_back_with_the_bogota_offset(self, tenant_user, animal):
        _, user = tenant_user
        payload = _vaccine_payload(animal.id, applied_at="2026-01-20T08:30:00")
        resp = _client(user).post(VACCINES_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["applied_at"] == "2026-01-20T08:30:00-05:00"

    def test_utc_input_is_converted_not_relabelled(self, tenant_user, animal):
        _, user = tenant_user
        c = _client(user)
        payload = _vaccine_payload(animal.id, applied_at="2026-01-20T13:30:00Z")
        record_id = c.post(VACCINES_URL, payload, format="json").data["id"]
        resp = c.get(f"{VACCINES_URL}{record_id}/")
        assert resp.data["applied_at"] == "2026-01-20T08:30:00-05:00"

    def test_rest_and_sync_emit_the_same_string(self, tenant_user, animal):
        from sync.serializers import VaccineRecordSyncSerializer

        _, user = tenant_user
        c = _client(user)
        payload = _vaccine_payload(animal.id, applied_at="2026-01-20T08:30:00")
        record_id = c.post(VACCINES_URL, payload, format="json").data["id"]
        rest_value = c.get(f"{VACCINES_URL}{record_id}/").data["applied_at"]
        record = VaccineRecord.objects.get(pk=record_id)
        assert VaccineRecordSyncSerializer(record).data["applied_at"] == rest_value
