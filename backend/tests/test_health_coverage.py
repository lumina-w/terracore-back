"""VaccineRecord paths the main health suites do not reach: import error messages
per field, malformed rows, the responsible-user rules, the facility filter, the
fail-closed tenant guard and the double delete.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError
from django.utils import timezone
from rest_framework.exceptions import NotFound
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import User
from animals.models import Animal
from facilities.models import Facility
from health.models import VaccineRecord
from health.serializers import VaccineRecordSerializer
from health.services import delete_vaccine_record
from health.views import VaccineRecordViewSet

pytestmark = pytest.mark.django_db

VACCINES_URL = "/api/v1/health/vaccines/"
IMPORT_URL = f"{VACCINES_URL}import/"


def _animal(tenant, code, facility=None):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("400"),
        location="potrero",
        purchase_price=Decimal("0"),
        facility=facility,
    )


def _payload(animal, **overrides):
    today = timezone.localdate()
    payload = {
        "animal": str(animal.pk),
        "vaccine_name": "Aftosa",
        "applied_at": str(today),
        "expires_at": str(today + timedelta(days=90)),
    }
    payload.update(overrides)
    return payload


def _row(**overrides):
    today = timezone.localdate()
    row = {
        "animal_code": "V-1",
        "vaccine_name": "Aftosa",
        "applied_at": str(today - timedelta(days=10)),
        "expires_at": str(today + timedelta(days=200)),
        "dose": "2",
        "unit": "ml",
        "result": "exitoso",
        "treatment_cost": "1000",
        "next_dose_applied": "No",
    }
    row.update(overrides)
    return row


def _record(tenant, animal, **kwargs):
    today = timezone.localdate()
    defaults = {"vaccine_name": "Aftosa", "applied_at": timezone.now(), "expires_at": today}
    defaults.update(kwargs)
    return VaccineRecord.objects.create(tenant=tenant, animal=animal, **defaults)


@pytest.fixture
def farm(users):
    admin, operator, readonly = users
    return {
        "tenant": admin.tenant,
        "admin": admin,
        "operator": operator,
        "readonly": readonly,
        "animal": _animal(admin.tenant, "V-1"),
    }


def _import(client, rows):
    return client.post(IMPORT_URL, {"records": rows}, format="json")


class TestImportErrorMessages:
    def test_unknown_result_lists_the_accepted_labels(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(result="malo")])
        assert response.status_code == 400
        message = response.data["errors"][0]["fields"]["result"][0]
        assert message.startswith("'malo' no es válido para 'Resultado'")
        assert "Exitoso" in message and "Reacción adversa" in message
        assert VaccineRecord.objects.count() == 0

    def test_empty_applied_at_is_reported_as_required(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(applied_at="")])
        assert response.status_code == 400
        fields = response.data["errors"][0]["fields"]
        assert fields["applied_at"] == ["Campo 'Fecha de aplicación' es requerido"]

    def test_bad_date_names_the_expected_format(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(expires_at="31/12/2030")])
        assert response.status_code == 400
        message = response.data["errors"][0]["fields"]["expires_at"][0]
        assert "'31/12/2030' no es una fecha válida (formato: YYYY-MM-DD)" in message

    def test_bad_decimal_is_reported(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(dose="dos")])
        assert response.status_code == 400
        message = response.data["errors"][0]["fields"]["dose"][0]
        assert message == "Campo 'Dosis': 'dos' no es un número decimal válido"

    def test_bad_yes_no_value_is_reported(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(next_dose_applied="quizás")])
        assert response.status_code == 400
        message = response.data["errors"][0]["fields"]["next_dose_applied"][0]
        assert message == "Campo 'Próxima dosis aplicada': 'quizás' no es válido. Usa Sí o No"

    def test_wrong_type_on_a_text_field_is_reported(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(vaccine_name={"a": 1})])
        assert response.status_code == 400
        message = response.data["errors"][0]["fields"]["vaccine_name"][0]
        assert message == "Campo 'Vacuna': tipo de dato incorrecto"

    def test_other_validator_messages_pass_through(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(dose="1.2345")])
        assert response.status_code == 400
        message = response.data["errors"][0]["fields"]["dose"][0]
        assert message == "Campo 'Dosis': Usa máximo 3 decimales."

    def test_row_that_is_not_an_object_fails_the_whole_file(self, farm, auth_client):
        response = _import(auth_client(farm["admin"]), [_row(), "texto suelto"])
        assert response.status_code == 400
        assert response.data["error_rows"] == [2]
        assert response.data["errors"][0]["fields"] == {"detail": ["La fila no es un objeto."]}
        assert VaccineRecord.objects.count() == 0

    def test_row_without_animal_code_or_uuid_needs_the_animal(self, farm, auth_client):
        row = _row()
        del row["animal_code"]
        response = _import(auth_client(farm["admin"]), [row])
        assert response.status_code == 400
        assert response.data["errors"][0]["fields"]["animal"][0] == "Campo 'Animal' es requerido"

    def test_row_with_animal_uuid_instead_of_code_is_imported(self, farm, auth_client):
        row = _row(animal=str(farm["animal"].pk))
        del row["animal_code"]
        response = _import(auth_client(farm["admin"]), [row])
        assert response.status_code == 201
        assert VaccineRecord.objects.get().animal == farm["animal"]


class TestResponsible:
    def test_admin_assigns_a_responsible_from_the_same_tenant(self, farm, auth_client):
        User.objects.filter(pk=farm["operator"].pk).update(position="Veterinario")
        response = auth_client(farm["admin"]).post(
            VACCINES_URL,
            _payload(farm["animal"], responsible=str(farm["operator"].pk)),
            format="json",
        )
        assert response.status_code == 201
        assert VaccineRecord.objects.get().responsible == farm["operator"]

    def test_responsible_from_another_tenant_does_not_resolve(self, farm, two_tenants, auth_client):
        _, tenant_b = two_tenants
        stranger = User.objects.create_user(
            email="x@b.com", password="pass1234", tenant=tenant_b, role=User.Role.ADMIN
        )
        response = auth_client(farm["admin"]).post(
            VACCINES_URL,
            _payload(farm["animal"], responsible=str(stranger.pk)),
            format="json",
        )
        assert response.status_code == 400
        assert "responsible" in response.data["errors"]
        assert VaccineRecord.objects.count() == 0

    def test_explicit_null_responsible_is_refused(self, farm, auth_client):
        response = auth_client(farm["admin"]).post(
            VACCINES_URL, _payload(farm["animal"], responsible=None), format="json"
        )
        assert response.status_code == 400
        assert "responsible" in response.data["errors"]
        assert VaccineRecord.objects.count() == 0

    def test_operator_creating_a_record_becomes_the_responsible(self, farm, auth_client):
        response = auth_client(farm["operator"]).post(
            VACCINES_URL, _payload(farm["animal"]), format="json"
        )
        assert response.status_code == 201
        assert VaccineRecord.objects.get().responsible == farm["operator"]

    def test_only_admin_changes_the_responsible(self, farm, auth_client):
        record = _record(farm["tenant"], farm["animal"], result="exitoso")
        response = auth_client(farm["operator"]).patch(
            f"{VACCINES_URL}{record.pk}/",
            {"responsible": str(farm["admin"].pk)},
            format="json",
        )
        assert response.status_code == 403
        assert response.data["detail"] == "Solo Admin puede cambiar el responsable."
        record.refresh_from_db()
        assert record.responsible is None


class TestSupplyPairing:
    def test_supply_without_quantity_is_rejected(self, farm, auth_client):
        from inventory.models import Supply

        supply = Supply.objects.create(
            tenant=farm["tenant"], name="Vacuna X", quantity=Decimal("10"), unit="ml"
        )
        response = auth_client(farm["admin"]).post(
            VACCINES_URL, _payload(farm["animal"], supply_used=str(supply.pk)), format="json"
        )
        assert response.status_code == 400
        assert response.data["errors"]["quantity_used"] == [
            "Requerido cuando se especifica supply_used."
        ]
        supply.refresh_from_db()
        assert supply.quantity == Decimal("10")

    def test_explicit_null_supply_creates_a_record_without_stock_movement(self, farm, auth_client):
        response = auth_client(farm["admin"]).post(
            VACCINES_URL, _payload(farm["animal"], supply_used=None), format="json"
        )
        assert response.status_code == 201
        assert "supply_decreased" not in response.data


class TestFacilityFilter:
    def test_list_filters_by_the_animal_facility(self, farm, auth_client):
        north = Facility.objects.create(tenant=farm["tenant"], name="Norte")
        south = Facility.objects.create(tenant=farm["tenant"], name="Sur")
        in_north = _record(farm["tenant"], _animal(farm["tenant"], "N-1", facility=north))
        _record(farm["tenant"], _animal(farm["tenant"], "S-1", facility=south))
        _record(farm["tenant"], farm["animal"])

        response = auth_client(farm["admin"]).get(VACCINES_URL, {"facility": str(north.pk)})
        assert response.status_code == 200
        assert [r["id"] for r in response.data] == [str(in_north.pk)]

    def test_facility_of_another_tenant_is_a_400(self, farm, two_tenants, auth_client):
        _, tenant_b = two_tenants
        foreign = Facility.objects.create(tenant=tenant_b, name="Ajena")
        response = auth_client(farm["admin"]).get(VACCINES_URL, {"facility": str(foreign.pk)})
        assert response.status_code == 400
        assert response.data["detail"] == "Sede no encontrada."


class TestDelete:
    def test_second_delete_of_the_same_record_is_not_found(self, farm):
        record = _record(farm["tenant"], farm["animal"])
        delete_vaccine_record(farm["tenant"], record, farm["admin"])
        record.refresh_from_db()
        assert record.deleted_at is not None
        with pytest.raises(NotFound):
            delete_vaccine_record(farm["tenant"], record, farm["admin"])

    def test_delete_from_another_tenant_is_not_found(self, farm, two_tenants):
        _, tenant_b = two_tenants
        record = _record(farm["tenant"], farm["animal"])
        with pytest.raises(NotFound):
            delete_vaccine_record(tenant_b, record, farm["admin"])
        record.refresh_from_db()
        assert record.deleted_at is None


class TestCreateIntegrityError:
    def test_database_conflict_becomes_a_field_error(self, farm, auth_client, monkeypatch):
        def boom(self, **kwargs):
            raise IntegrityError("duplicate")

        monkeypatch.setattr(VaccineRecordSerializer, "save", boom)
        response = auth_client(farm["admin"]).post(
            VACCINES_URL, _payload(farm["animal"]), format="json"
        )
        assert response.status_code == 400
        assert response.data["errors"]["code"] == ["Ya existe un registro con este código."]


class TestFailClosedWithoutTenant:
    """The middleware already answers 401 before a request without a tenant
    reaches the view; the view still refuses on its own if it ever gets one."""

    @pytest.mark.parametrize(
        "method,actions,data",
        [
            ("get", {"get": "list"}, None),
            ("post", {"post": "create"}, {}),
        ],
    )
    def test_view_refuses_a_request_without_tenant(self, farm, method, actions, data):
        factory = APIRequestFactory()
        request = getattr(factory, method)(VACCINES_URL, data, format="json")
        force_authenticate(request, user=farm["admin"])
        request.tenant = None
        response = VaccineRecordViewSet.as_view(actions)(request)
        assert response.status_code == 403
        assert str(response.data["detail"]) == "Tenant no identificado."


def test_record_string_names_vaccine_and_animal(farm):
    record = _record(farm["tenant"], farm["animal"])
    assert str(record).startswith("Aftosa")
    assert "V-1" in str(record)
