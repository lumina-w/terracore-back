"""Animal CRUD, required fields validation, purchase_price, filters, free-form location, note, health, bulk-delete."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from health.models import VaccineRecord

ANIMALS_URL = "/api/v1/animals/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FarmAnimals")
    user = User.objects.create_user(
        email="admin@farmanimals.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _full_payload(code="T1", **overrides):
    payload = {
        "code": code,
        "name": "Test Animal",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2020-01-15",
        "weight_kg": "500.00",
        "health_status": "sano",
        "location": "Establo Norte",
        "purchase_price": "2000000.00",
    }
    payload.update(overrides)
    return payload


def _make_animal(tenant, code, **kwargs):
    defaults = {
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": date(2020, 1, 15),
        "weight_kg": Decimal("500.00"),
        "location": "Establo Norte",
        "purchase_price": Decimal("2000000.00"),
    }
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, code=code, **defaults)


# ── Required fields validation ─────────────────────────────────────────────────


@pytest.mark.django_db
class TestRequiredFields:
    def test_missing_breed_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["breed"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "breed" in resp.data.get("errors", {})

    def test_missing_birth_date_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["birth_date"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "birth_date" in resp.data.get("errors", {})

    def test_missing_weight_kg_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["weight_kg"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "weight_kg" in resp.data.get("errors", {})

    def test_missing_location_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["location"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "location" in resp.data.get("errors", {})

    def test_missing_purchase_price_returns_400(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        del payload["purchase_price"]
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "purchase_price" in resp.data.get("errors", {})

    def test_all_fields_present_returns_201(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(ANIMALS_URL, _full_payload(), format="json")
        assert resp.status_code == 201


# ── purchase_price in API responses ───────────────────────────────────────────


@pytest.mark.django_db
class TestPurchasePrice:
    def test_post_response_includes_purchase_price(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(ANIMALS_URL, _full_payload(), format="json")
        assert resp.status_code == 201
        assert "purchase_price" in resp.data
        assert resp.data["purchase_price"] == "2000000.00"

    def test_get_list_includes_purchase_price(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P1", purchase_price=Decimal("1500000.00"))
        resp = _client(user).get(ANIMALS_URL)
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert "purchase_price" in resp.data[0]
        assert Decimal(resp.data[0]["purchase_price"]) == Decimal("1500000.00")

    def test_get_detail_includes_purchase_price(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "P2", purchase_price=Decimal("3000000.00"))
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/")
        assert resp.status_code == 200
        assert Decimal(resp.data["purchase_price"]) == Decimal("3000000.00")


# ── Filters ────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestFilters:
    def test_filter_by_location(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "L1", location="Establo Norte")
        _make_animal(tenant, "L2", location="Gallinero")
        resp = _client(user).get(ANIMALS_URL, {"location": "Establo Norte"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert resp.data[0]["location"] == "Establo Norte"

    def test_location_filter_icontains(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "L3", location="Establo Norte")
        _make_animal(tenant, "L4", location="Establo Sur")
        _make_animal(tenant, "L5", location="Gallinero")
        resp = _client(user).get(ANIMALS_URL, {"location": "establo"})
        assert resp.status_code == 200
        assert len(resp.data) == 2
        locations = {a["location"] for a in resp.data}
        assert locations == {"Establo Norte", "Establo Sur"}

    def test_filter_weight_min(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "W1", weight_kg=Decimal("300.00"))
        _make_animal(tenant, "W2", weight_kg=Decimal("600.00"))
        resp = _client(user).get(ANIMALS_URL, {"weight_min": "500"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["weight_kg"]) >= Decimal("500")

    def test_filter_weight_max(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "W3", weight_kg=Decimal("300.00"))
        _make_animal(tenant, "W4", weight_kg=Decimal("600.00"))
        resp = _client(user).get(ANIMALS_URL, {"weight_max": "400"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["weight_kg"]) <= Decimal("400")

    def test_filter_weight_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "W5", weight_kg=Decimal("200.00"))
        _make_animal(tenant, "W6", weight_kg=Decimal("400.00"))
        _make_animal(tenant, "W7", weight_kg=Decimal("700.00"))
        resp = _client(user).get(ANIMALS_URL, {"weight_min": "300", "weight_max": "500"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["weight_kg"]) == Decimal("400.00")

    def test_filter_price_min(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P1", purchase_price=Decimal("1000000.00"))
        _make_animal(tenant, "P2", purchase_price=Decimal("3000000.00"))
        resp = _client(user).get(ANIMALS_URL, {"price_min": "2000000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["purchase_price"]) >= Decimal("2000000")

    def test_filter_price_max(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P3", purchase_price=Decimal("1000000.00"))
        _make_animal(tenant, "P4", purchase_price=Decimal("3000000.00"))
        resp = _client(user).get(ANIMALS_URL, {"price_max": "2000000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["purchase_price"]) <= Decimal("2000000")

    def test_filter_price_range(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "P5", purchase_price=Decimal("500000.00"))
        _make_animal(tenant, "P6", purchase_price=Decimal("2000000.00"))
        _make_animal(tenant, "P7", purchase_price=Decimal("5000000.00"))
        resp = _client(user).get(ANIMALS_URL, {"price_min": "1000000", "price_max": "3000000"})
        assert resp.status_code == 200
        assert len(resp.data) == 1
        assert Decimal(resp.data[0]["purchase_price"]) == Decimal("2000000.00")


# ── Free-form location ─────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestFreeFormLocation:
    def test_location_free_form(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(
            ANIMALS_URL, _full_payload(location="Establo norte"), format="json"
        )
        assert resp.status_code == 201
        assert resp.data["location"] == "Establo norte"

    def test_location_free_form_custom(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(
            ANIMALS_URL, _full_payload(code="C2", location="Potrero ovejas"), format="json"
        )
        assert resp.status_code == 201
        assert resp.data["location"] == "Potrero ovejas"

    def test_location_required(self, tenant_admin):
        _, user = tenant_admin
        payload = _full_payload()
        payload["location"] = ""
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 400
        assert "location" in resp.data.get("errors", {})


IMPORT_URL = "/api/v1/animals/import/"


def _import_payload(**overrides):
    base = {
        "code": "IMP1",
        "name": "Import Animal",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-03-10",
        "weight_kg": "450.00",
        "health_status": "sano",
        "location": "Establo Norte",
        "purchase_price": "1500000.00",
    }
    base.update(overrides)
    return base


# ── Bulk import error format ───────────────────────────────────────────────────


@pytest.mark.django_db
class TestBulkImportErrors:
    def test_csv_error_includes_field(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload(weight_kg="no-es-numero")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        assert len(resp.data["errors"]) >= 1
        error = resp.data["errors"][0]
        assert "fields" in error
        assert "weight_kg" in error["fields"]

    def test_csv_error_message_clarity_required(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload(purchase_price="")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        error = resp.data["errors"][0]
        assert "purchase_price" in error["fields"]
        detail = error["fields"]["purchase_price"][0]
        assert "Precio" in detail
        assert "requerido" in detail

    def test_csv_error_message_clarity_invalid_choice(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload(type="perro")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        error = resp.data["errors"][0]
        assert "type" in error["fields"]
        detail = error["fields"]["type"][0]
        assert "perro" in detail
        assert "Bovino" in detail

    def test_csv_error_message_clarity_invalid_decimal(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload(weight_kg="abc")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        error = resp.data["errors"][0]
        assert "weight_kg" in error["fields"]
        detail = error["fields"]["weight_kg"][0]
        assert "Peso" in detail
        assert "decimal" in detail

    def test_csv_error_message_clarity_invalid_date(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload(birth_date="32-13-2020")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        error = resp.data["errors"][0]
        assert "birth_date" in error["fields"]
        detail = error["fields"]["birth_date"][0]
        assert "fecha" in detail.lower()
        assert "YYYY-MM-DD" in detail

    def test_csv_multiple_errors_per_row(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload(weight_kg="abc", purchase_price="")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        error = resp.data["errors"][0]
        assert "weight_kg" in error["fields"]
        assert "purchase_price" in error["fields"]

    def test_csv_duplicate_code_error_includes_field(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "IMP1")
        records = [_import_payload(code="IMP1")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        assert any("code" in e["fields"] for e in resp.data["errors"])

    def test_csv_valid_record_succeeds(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload()]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 201
        assert resp.data["status"] == "SUCCESS"
        assert resp.data["created"] == 1


# ── Atomic bulk import ─────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAtomicBulkImport:
    def test_atomic_import_all_valid(self, tenant_admin):
        tenant, user = tenant_admin
        records = [_import_payload(code=f"A{i}") for i in range(10)]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 201
        assert resp.data["status"] == "SUCCESS"
        assert resp.data["created"] == 10
        assert Animal.objects.filter(tenant=tenant).count() == 10

    def test_atomic_import_one_invalid_creates_nothing(self, tenant_admin):
        tenant, user = tenant_admin
        records = [_import_payload(code=f"B{i}") for i in range(5)]
        records.append(_import_payload(code="BAD", weight_kg="not-a-number"))
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        assert resp.data["status"] == "VALIDATION_FAILED"
        assert Animal.objects.filter(tenant=tenant).count() == 0

    def test_response_lists_exact_error_rows(self, tenant_admin):
        _, user = tenant_admin
        records = [
            _import_payload(code="R1", weight_kg="bad"),
            _import_payload(code="R2"),
            _import_payload(code="R3"),
            _import_payload(code="R4"),
            _import_payload(code="R5", type="perro"),
            _import_payload(code="R6"),
            _import_payload(code="R7"),
            _import_payload(code="R8"),
            _import_payload(code="R9"),
            _import_payload(code="R10", birth_date="99-99-9999"),
        ]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        assert resp.data["error_rows"] == [1, 5, 10]
        assert resp.data["error_count"] == 3
        assert resp.data["total_rows"] == 10

    def test_response_includes_field_level_details(self, tenant_admin):
        _, user = tenant_admin
        records = [_import_payload(code="FD1", weight_kg="bad", purchase_price="")]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        error = resp.data["errors"][0]
        assert error["row"] == 1
        assert "weight_kg" in error["fields"]
        assert "purchase_price" in error["fields"]
        assert isinstance(error["fields"]["weight_kg"], list)

    def test_no_partial_records_on_validation_fail(self, tenant_admin):
        tenant, user = tenant_admin
        records = [
            _import_payload(code="P1"),
            _import_payload(code="P2"),
            _import_payload(code="P3", weight_kg="invalid"),
        ]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        assert Animal.objects.filter(tenant=tenant).count() == 0

    def test_csv_internal_duplicate_code_detected(self, tenant_admin):
        _, user = tenant_admin
        records = [
            _import_payload(code="DUP1"),
            _import_payload(code="DUP1"),
        ]
        resp = _client(user).post(IMPORT_URL, {"records": records}, format="json")
        assert resp.status_code == 400
        assert resp.data["status"] == "VALIDATION_FAILED"
        assert any("code" in e["fields"] for e in resp.data["errors"])


BULK_DELETE_URL = "/api/v1/animals/bulk-delete/"


# ── Note field ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAnimalNote:
    def test_animal_note_field(self, tenant_admin):
        tenant, user = tenant_admin
        payload = _full_payload(note="Observación de prueba")
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 201
        assert resp.data["note"] == "Observación de prueba"

    def test_animal_note_persisted_and_retrieved(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "N1", note="Nota guardada")
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/")
        assert resp.status_code == 200
        assert resp.data["note"] == "Nota guardada"

    def test_animal_note_optional(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(ANIMALS_URL, _full_payload(), format="json")
        assert resp.status_code == 201
        assert resp.data.get("note", "") in ("", None)


# ── Health endpoint ───────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestAnimalHealthEndpoint:
    def _make_vaccine(self, tenant, animal, vaccine_name, days_applied=-30, days_expires=5):
        today = timezone.localdate()
        return VaccineRecord.objects.create(
            tenant=tenant,
            animal=animal,
            vaccine_name=vaccine_name,
            applied_at=today + timedelta(days=days_applied),
            expires_at=today + timedelta(days=days_expires),
        )

    def test_animal_health_endpoint_returns_vaccinations(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "H1")
        self._make_vaccine(tenant, animal, "Triple Bovina")
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/health/")
        assert resp.status_code == 200
        assert resp.data["animal_id"] == animal.code
        assert resp.data["name"] == animal.name
        assert len(resp.data["vaccinations"]) == 1
        vac = resp.data["vaccinations"][0]
        assert vac["vaccine"] == "Triple Bovina"
        assert vac["veterinarian"] is None

    def test_animal_health_upcoming_boosters(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "H2")
        self._make_vaccine(tenant, animal, "Triple Bovina", days_expires=5)
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/health/")
        assert resp.status_code == 200
        boosters = resp.data["upcoming_boosters"]
        assert len(boosters) == 1
        assert boosters[0]["vaccine"] == "Triple Bovina"
        assert boosters[0]["days_until"] == 5

    def test_animal_health_no_upcoming_when_far(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "H3")
        self._make_vaccine(tenant, animal, "Triple Bovina", days_expires=60)
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/health/")
        assert resp.status_code == 200
        assert resp.data["upcoming_boosters"] == []

    def test_animal_health_404_other_tenant(self, tenant_admin):
        tenant, user = tenant_admin
        other_tenant = Tenant.objects.create(name="OtroFarm")
        animal = _make_animal(other_tenant, "H4")
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/health/")
        assert resp.status_code == 404


# ── Bulk delete ───────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestBulkDeleteAnimals:
    def test_bulk_delete_success(self, tenant_admin):
        tenant, user = tenant_admin
        animals = [_make_animal(tenant, f"BD{i}") for i in range(3)]
        ids = [str(a.pk) for a in animals]
        resp = _client(user).post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 3
        assert "3 animales eliminados" in resp.data["message"]
        assert Animal.objects.filter(tenant=tenant, deleted_at__isnull=False).count() == 3
        assert Animal.objects.filter(tenant=tenant, deleted_at__isnull=True).count() == 0

    def test_bulk_delete_validation_empty_ids(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(BULK_DELETE_URL, {"ids": []}, format="json")
        assert resp.status_code == 400

    def test_bulk_delete_validation_missing_ids(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(BULK_DELETE_URL, {}, format="json")
        assert resp.status_code == 400

    def test_bulk_delete_atomic_invalid_id_rejects_all(self, tenant_admin):
        tenant, user = tenant_admin
        animals = [_make_animal(tenant, f"BA{i}") for i in range(3)]
        ids = [str(a.pk) for a in animals]
        ids.append("00000000-0000-0000-0000-000000000000")
        resp = _client(user).post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert resp.status_code == 400
        assert Animal.objects.filter(tenant=tenant).count() == 3

    def test_bulk_delete_cross_tenant_rejected(self, tenant_admin):
        tenant, user = tenant_admin
        other_tenant = Tenant.objects.create(name="OtroFarmBD")
        other_animal = _make_animal(other_tenant, "OBD1")
        resp = _client(user).post(BULK_DELETE_URL, {"ids": [str(other_animal.pk)]}, format="json")
        assert resp.status_code == 400
        assert Animal.objects.filter(tenant=other_tenant).count() == 1


# ── created_at (read-only, exposed) ─────────────────────────────────────────


@pytest.mark.django_db
class TestCreatedAt:
    def test_created_at_in_post_response(self, tenant_admin):
        _, user = tenant_admin
        resp = _client(user).post(ANIMALS_URL, _full_payload(), format="json")
        assert resp.status_code == 201
        assert resp.data.get("created_at")

    def test_created_at_in_get_response(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "CA1")
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/")
        assert resp.status_code == 200
        assert resp.data.get("created_at")

    def test_created_at_ignored_as_input(self, tenant_admin):
        """created_at is read-only: a client-supplied value is ignored, never trusted."""
        _, user = tenant_admin
        payload = _full_payload(created_at="2000-01-01T00:00:00Z")
        resp = _client(user).post(ANIMALS_URL, payload, format="json")
        assert resp.status_code == 201
        assert not resp.data["created_at"].startswith("2000-01-01")


# ── Update with duplicate code (IntegrityError -> 400) ─────────────────────


@pytest.mark.django_db
class TestUpdateDuplicateCode:
    def test_update_to_existing_code_returns_400_not_500(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "DUPA")
        other = _make_animal(tenant, "DUPB")
        resp = _client(user).patch(f"{ANIMALS_URL}{other.pk}/", {"code": "DUPA"}, format="json")
        assert resp.status_code == 400
        assert "code" in resp.data.get("errors", {})

    def test_update_own_code_to_itself_still_works(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "SAME")
        resp = _client(user).patch(f"{ANIMALS_URL}{animal.pk}/", {"code": "SAME"}, format="json")
        assert resp.status_code == 200

    def test_update_unrelated_field_still_works(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "UPD1")
        resp = _client(user).patch(
            f"{ANIMALS_URL}{animal.pk}/", {"name": "Nuevo nombre"}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["name"] == "Nuevo nombre"


# ── Health endpoint: veterinarian full name, soft-delete, facility scope ───


@pytest.mark.django_db
class TestAnimalHealthEndpointExtra:
    def test_veterinarian_uses_full_name_not_get_full_name(self, tenant_admin):
        """User has no get_full_name(); the view must read the full_name field."""
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "HV1")
        vet = User.objects.create_user(
            email="vet@farmanimals.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
            full_name="Vet Erinaria",
        )
        today = timezone.localdate()
        VaccineRecord.objects.create(
            tenant=tenant,
            animal=animal,
            vaccine_name="Rabia",
            applied_at=today,
            expires_at=today + timedelta(days=10),
            responsible=vet,
        )
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/health/")
        assert resp.status_code == 200
        assert resp.data["vaccinations"][0]["veterinarian"] == "Vet Erinaria"

    def test_soft_deleted_vaccine_records_excluded(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "HV2")
        today = timezone.localdate()
        deleted = VaccineRecord.objects.create(
            tenant=tenant,
            animal=animal,
            vaccine_name="Borrada",
            applied_at=today,
            expires_at=today + timedelta(days=10),
        )
        deleted.soft_delete()
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/health/")
        assert resp.status_code == 200
        assert resp.data["vaccinations"] == []

    def test_soft_deleted_animal_returns_404(self, tenant_admin):
        tenant, user = tenant_admin
        animal = _make_animal(tenant, "HV3")
        animal.soft_delete()
        resp = _client(user).get(f"{ANIMALS_URL}{animal.pk}/health/")
        assert resp.status_code == 404

    def test_facility_scoped_user_cannot_see_other_facility_animal(self, tenant_admin):
        tenant, user = tenant_admin
        facility_a = Facility.objects.create(tenant=tenant, name="Sede A")
        facility_b = Facility.objects.create(tenant=tenant, name="Sede B")
        scoped_user = User.objects.create_user(
            email="scoped@farmanimals.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
        UserFacilityPermission.objects.create(tenant=tenant, user=scoped_user, facility=facility_a)
        animal_in_b = _make_animal(tenant, "HV4", facility=facility_b)
        resp = _client(scoped_user).get(f"{ANIMALS_URL}{animal_in_b.pk}/health/")
        assert resp.status_code == 404

    def test_facility_scoped_user_sees_their_facility_animal(self, tenant_admin):
        tenant, user = tenant_admin
        facility_a = Facility.objects.create(tenant=tenant, name="Sede A")
        scoped_user = User.objects.create_user(
            email="scoped2@farmanimals.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
        UserFacilityPermission.objects.create(tenant=tenant, user=scoped_user, facility=facility_a)
        animal_in_a = _make_animal(tenant, "HV5", facility=facility_a)
        resp = _client(scoped_user).get(f"{ANIMALS_URL}{animal_in_a.pk}/health/")
        assert resp.status_code == 200


# ── Bulk delete: facility scope ─────────────────────────────────────────────


@pytest.mark.django_db
class TestBulkDeleteFacilityScope:
    def test_admin_with_a_permission_row_is_not_scoped_on_bulk_delete(self, tenant_admin):
        # El admin ve todas las sedes: una fila de permiso no lo acota (y borrar en
        # lote es solo de Admin, así que el recorte por sede ya no aplica aquí).
        tenant, user = tenant_admin
        facility_a = Facility.objects.create(tenant=tenant, name="Sede A")
        facility_b = Facility.objects.create(tenant=tenant, name="Sede B")
        scoped_user = User.objects.create_user(
            email="scoped3@farmanimals.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
        )
        UserFacilityPermission.objects.create(tenant=tenant, user=scoped_user, facility=facility_a)
        animal_in_b = _make_animal(tenant, "BDF1", facility=facility_b)
        resp = _client(scoped_user).post(
            BULK_DELETE_URL, {"ids": [str(animal_in_b.pk)]}, format="json"
        )
        assert resp.status_code == 200
        assert Animal.objects.get(pk=animal_in_b.pk).deleted_at is not None

    def test_scoped_user_can_bulk_delete_their_facility_animal(self, tenant_admin):
        tenant, user = tenant_admin
        facility_a = Facility.objects.create(tenant=tenant, name="Sede A")
        scoped_user = User.objects.create_user(
            email="scoped4@farmanimals.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.ADMIN,
        )
        UserFacilityPermission.objects.create(tenant=tenant, user=scoped_user, facility=facility_a)
        animal_in_a = _make_animal(tenant, "BDF2", facility=facility_a)
        resp = _client(scoped_user).post(
            BULK_DELETE_URL, {"ids": [str(animal_in_a.pk)]}, format="json"
        )
        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 1
        assert Animal.objects.get(pk=animal_in_a.pk).deleted_at is not None


# ── A deleted animal frees its code ───────────────────────────────────────────


@pytest.mark.django_db
class TestDeletedAnimalFreesItsCode:
    def test_create_reuses_the_code_of_a_deleted_animal(self, tenant_admin):
        tenant, user = tenant_admin
        gone = _make_animal(tenant, "BOV-001")
        assert _client(user).delete(f"{ANIMALS_URL}{gone.id}/").status_code == 204

        resp = _client(user).post(ANIMALS_URL, _full_payload(code="BOV-001"), format="json")

        assert resp.status_code == 201
        assert Animal.objects.filter(tenant=tenant, code="BOV-001").count() == 2
        assert (
            Animal.objects.filter(tenant=tenant, code="BOV-001", deleted_at__isnull=True).count()
            == 1
        )

    def test_import_reuses_the_code_of_a_deleted_animal(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "IMP1").soft_delete()

        resp = _client(user).post(IMPORT_URL, {"records": [_import_payload()]}, format="json")

        assert resp.status_code == 201
        assert resp.data["created"] == 1

    def test_update_to_the_code_of_a_deleted_animal_reuses_it(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "BOV-001").soft_delete()
        animal = _make_animal(tenant, "BOV-002")

        resp = _client(user).patch(f"{ANIMALS_URL}{animal.id}/", {"code": "BOV-001"}, format="json")

        assert resp.status_code == 200
        animal.refresh_from_db()
        assert animal.code == "BOV-001"

    def test_two_live_animals_still_cannot_share_a_code(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "BOV-001").soft_delete()
        _make_animal(tenant, "BOV-001")

        resp = _client(user).post(ANIMALS_URL, _full_payload(code="BOV-001"), format="json")

        assert resp.status_code == 400
        assert "code" in resp.data["errors"]

    def test_import_still_flags_the_code_of_a_live_animal(self, tenant_admin):
        tenant, user = tenant_admin
        _make_animal(tenant, "IMP1")

        resp = _client(user).post(IMPORT_URL, {"records": [_import_payload()]}, format="json")

        assert resp.status_code == 400
        assert "code" in resp.data["errors"][0]["fields"]
