"""Animal list filters, the herd-exit rules, CSV import error messages, the
per-animal health view and bulk delete, including the fail-closed tenant guard.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from animals.models import Animal
from animals.views import AnimalHealthView, AnimalViewSet, BulkDeleteAnimalView
from facilities.models import Facility
from health.models import VaccineRecord

pytestmark = pytest.mark.django_db

ANIMALS_URL = "/api/v1/animals/"
IMPORT_URL = f"{ANIMALS_URL}import/"
BULK_DELETE_URL = f"{ANIMALS_URL}bulk-delete/"


def _animal(tenant, code, **kwargs):
    defaults = {
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": date(2020, 1, 1),
        "weight_kg": Decimal("400"),
        "location": "potrero norte",
        "purchase_price": Decimal("1000"),
        "acquired_at": date(2020, 6, 1),
    }
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, code=code, **defaults)


@pytest.fixture
def farm(users):
    admin, operator, readonly = users
    return {"tenant": admin.tenant, "admin": admin, "operator": operator, "readonly": readonly}


def _codes(response):
    assert response.status_code == 200, response.data
    return sorted(a["code"] for a in response.data)


class TestListFilters:
    @pytest.fixture
    def herd(self, farm):
        tenant = farm["tenant"]
        north = Facility.objects.create(tenant=tenant, name="Norte")
        _animal(
            tenant,
            "A-1",
            name="Lucera",
            breed="Holstein",
            location="potrero norte",
            weight_kg=Decimal("300"),
            purchase_price=Decimal("500"),
            birth_date=date(2019, 5, 1),
            facility=north,
        )
        _animal(
            tenant,
            "A-2",
            type="porcino",
            breed="Duroc",
            location="corral sur",
            health_status="enfermo",
            weight_kg=Decimal("120"),
            purchase_price=Decimal("3000"),
            birth_date=date(2022, 3, 1),
            acquired_at=date(2022, 4, 1),
        )
        _animal(
            tenant,
            "A-3",
            breed="Brahman",
            health_status="fallecido",
            location="establo",
            exit_reason="muerte",
            sale_value=Decimal("0"),
            exited_at=date(2024, 1, 1),
        )
        return {"north": north}

    def test_search_matches_name_code_breed_and_location(self, farm, herd, auth_client):
        client = auth_client(farm["admin"])
        assert _codes(client.get(ANIMALS_URL, {"search": "lucera"})) == ["A-1"]
        assert _codes(client.get(ANIMALS_URL, {"search": "duroc"})) == ["A-2"]
        assert _codes(client.get(ANIMALS_URL, {"search": "establo"})) == ["A-3"]

    def test_facility_filter(self, farm, herd, auth_client):
        response = auth_client(farm["admin"]).get(ANIMALS_URL, {"facility": str(herd["north"].pk)})
        assert _codes(response) == ["A-1"]

    def test_multi_value_type_status_location_and_breed(self, farm, herd, auth_client):
        client = auth_client(farm["admin"])
        assert _codes(client.get(f"{ANIMALS_URL}?type=porcino&type=ovino")) == ["A-2"]
        assert _codes(client.get(f"{ANIMALS_URL}?health_status=enfermo&health_status=sano")) == [
            "A-1",
            "A-2",
        ]
        assert _codes(client.get(f"{ANIMALS_URL}?location=norte&location=sur")) == ["A-1", "A-2"]
        assert _codes(client.get(f"{ANIMALS_URL}?breed=holst&breed=brah")) == ["A-1", "A-3"]

    @pytest.mark.parametrize(
        "param,value,message",
        [
            ("type", "dragon", "Tipo inválido"),
            ("health_status", "zombi", "Estado de salud inválido"),
            ("weight_min", "abc", "weight_min debe ser un número válido."),
            ("weight_max", "abc", "weight_max debe ser un número válido."),
            ("price_min", "abc", "price_min debe ser un número válido."),
            ("price_max", "abc", "price_max debe ser un número válido."),
            ("created_month", "2025", "created_month debe tener formato YYYY-MM."),
            ("ordering", "password", "Ordenamiento inválido."),
        ],
    )
    def test_invalid_filter_values_are_400_with_detail(
        self, farm, herd, auth_client, param, value, message
    ):
        response = auth_client(farm["admin"]).get(ANIMALS_URL, {param: value})
        assert response.status_code == 400
        assert message in response.data["detail"]

    def test_weight_and_price_ranges(self, farm, herd, auth_client):
        client = auth_client(farm["admin"])
        assert _codes(client.get(ANIMALS_URL, {"weight_min": "200"})) == ["A-1", "A-3"]
        assert _codes(client.get(ANIMALS_URL, {"weight_max": "200"})) == ["A-2"]
        assert _codes(client.get(ANIMALS_URL, {"price_min": "2000"})) == ["A-2"]
        assert _codes(client.get(ANIMALS_URL, {"price_max": "800"})) == ["A-1"]

    def test_birth_date_range(self, farm, herd, auth_client):
        client = auth_client(farm["admin"])
        assert _codes(client.get(ANIMALS_URL, {"birth_date_min": "2021-01-01"})) == ["A-2"]
        assert _codes(client.get(ANIMALS_URL, {"birth_date_max": "2019-12-31"})) == ["A-1"]

    def test_created_month_and_new_month(self, farm, herd, auth_client):
        client = auth_client(farm["admin"])
        this_month = timezone.now().strftime("%Y-%m")
        assert _codes(client.get(ANIMALS_URL, {"created_month": this_month})) == [
            "A-1",
            "A-2",
            "A-3",
        ]
        assert _codes(client.get(ANIMALS_URL, {"created_month": "2001-01"})) == []
        assert _codes(client.get(ANIMALS_URL, {"new_month": "true"})) == ["A-1", "A-2", "A-3"]

    def test_exited_and_exclude_dead(self, farm, herd, auth_client):
        client = auth_client(farm["admin"])
        assert _codes(client.get(ANIMALS_URL, {"exited": "true"})) == ["A-3"]
        assert _codes(client.get(ANIMALS_URL, {"exited": "false"})) == ["A-1", "A-2"]
        assert _codes(client.get(ANIMALS_URL, {"exclude_dead": "true"})) == ["A-1", "A-2"]

    def test_ordering(self, farm, herd, auth_client):
        response = auth_client(farm["admin"]).get(ANIMALS_URL, {"ordering": "-weight_kg"})
        assert response.status_code == 200
        assert [a["code"] for a in response.data] == ["A-3", "A-1", "A-2"]

    def test_other_tenant_animals_never_appear(self, farm, herd, two_tenants, auth_client):
        _, tenant_b = two_tenants
        _animal(tenant_b, "B-1", name="Lucera")
        response = auth_client(farm["admin"]).get(ANIMALS_URL, {"search": "lucera"})
        assert _codes(response) == ["A-1"]


class TestHerdExit:
    @pytest.fixture
    def cow(self, farm):
        return _animal(farm["tenant"], "E-1")

    def _patch(self, client, animal, data):
        return client.patch(f"{ANIMALS_URL}{animal.pk}/", data, format="json")

    def test_sale_is_recorded(self, farm, cow, auth_client):
        response = self._patch(
            auth_client(farm["admin"]),
            cow,
            {"exit_reason": "venta", "sale_value": "2500000", "exited_at": "2024-02-01"},
        )
        assert response.status_code == 200
        cow.refresh_from_db()
        assert cow.exit_reason == "venta"
        assert cow.sale_value == Decimal("2500000")

    def test_death_marks_the_animal_as_deceased(self, farm, cow, auth_client):
        response = self._patch(
            auth_client(farm["admin"]),
            cow,
            {"exit_reason": "muerte", "sale_value": "0", "exited_at": "2024-02-01"},
        )
        assert response.status_code == 200
        cow.refresh_from_db()
        assert cow.health_status == Animal.HealthStatus.FALLECIDO

    def test_exit_needs_date_and_value(self, farm, cow, auth_client):
        response = self._patch(auth_client(farm["admin"]), cow, {"exit_reason": "otro"})
        assert response.status_code == 400
        assert set(response.data["errors"]) == {"exited_at", "sale_value", "exit_note"}
        cow.refresh_from_db()
        assert cow.exit_reason is None

    def test_only_a_sale_has_a_value(self, farm, cow, auth_client):
        response = self._patch(
            auth_client(farm["admin"]),
            cow,
            {"exit_reason": "otro", "sale_value": "100", "exited_at": "2024-02-01"},
        )
        assert response.status_code == 400
        assert response.data["errors"]["sale_value"] == [
            "Solo una venta tiene valor de venta: escribe 0."
        ]

    def test_exit_cannot_predate_acquisition(self, farm, cow, auth_client):
        response = self._patch(
            auth_client(farm["admin"]),
            cow,
            {"exit_reason": "venta", "sale_value": "1", "exited_at": "2020-01-15"},
        )
        assert response.status_code == 400
        assert "exited_at" in response.data["errors"]

    def test_exit_date_cannot_be_in_the_future(self, farm, cow, auth_client):
        tomorrow = timezone.localdate() + timedelta(days=1)
        response = self._patch(
            auth_client(farm["admin"]),
            cow,
            {"exit_reason": "venta", "sale_value": "1", "exited_at": str(tomorrow)},
        )
        assert response.status_code == 400
        assert "exited_at" in response.data["errors"]

    def test_value_without_reason_is_rejected(self, farm, cow, auth_client):
        response = self._patch(auth_client(farm["admin"]), cow, {"sale_value": "10"})
        assert response.status_code == 400
        assert response.data["errors"]["exit_reason"] == ["Indica el motivo de salida del animal."]

    def test_null_reason_reverts_the_whole_exit(self, farm, cow, auth_client):
        Animal.objects.filter(pk=cow.pk).update(
            exit_reason="venta", sale_value=Decimal("10"), exited_at=date(2024, 1, 1)
        )
        response = self._patch(auth_client(farm["admin"]), cow, {"exit_reason": None})
        assert response.status_code == 200
        cow.refresh_from_db()
        assert (cow.exit_reason, cow.sale_value, cow.exited_at) == (None, None, None)

    def test_acquisition_cannot_predate_birth(self, farm, cow, auth_client):
        response = self._patch(auth_client(farm["admin"]), cow, {"acquired_at": "2019-01-01"})
        assert response.status_code == 400
        assert response.data["errors"]["acquired_at"] == [
            "La fecha de adquisición no puede ser anterior al nacimiento."
        ]

    def test_duplicate_code_on_update_is_a_field_error(self, farm, cow, auth_client):
        _animal(farm["tenant"], "E-2")
        response = self._patch(auth_client(farm["admin"]), cow, {"code": "E-2"})
        assert response.status_code == 400
        assert response.data["errors"]["code"] == [
            "Ya existe un animal con este código en esta finca."
        ]


def _row(code="IMP-1", **overrides):
    row = {
        "code": code,
        "name": "Importada",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-01-01",
        "weight_kg": "350",
        "health_status": "sano",
        "location": "potrero",
        "purchase_price": "1000",
        "acquired_at": "2021-02-01",
        "exit_reason": "",
        "sale_value": "",
        "exited_at": "",
    }
    row.update(overrides)
    return row


class TestImport:
    def _post(self, client, rows):
        return client.post(IMPORT_URL, {"records": rows}, format="json")

    def _fields(self, response, index=0):
        assert response.status_code == 400
        return response.data["errors"][index]["fields"]

    def test_blank_exit_columns_import_an_animal_still_in_the_herd(self, farm, auth_client):
        response = self._post(auth_client(farm["admin"]), [_row()])
        assert response.status_code == 201
        animal = Animal.objects.get(code="IMP-1")
        assert animal.exit_reason is None and animal.exited_at is None

    def test_invalid_type_and_status_list_the_accepted_labels(self, farm, auth_client):
        fields = self._fields(
            self._post(auth_client(farm["admin"]), [_row(type="dragon", health_status="zombi")])
        )
        assert fields["type"][0].startswith("'dragon' no es válido para 'Tipo'")
        assert "Bovino" in fields["type"][0]
        assert "Saludable" in fields["health_status"][0]

    def test_invalid_exit_reason_lists_the_choice_error(self, farm, auth_client):
        fields = self._fields(self._post(auth_client(farm["admin"]), [_row(exit_reason="robo")]))
        assert fields["exit_reason"][0].startswith("'robo' no es válido para 'Motivo de salida'")

    def test_date_and_number_messages(self, farm, auth_client):
        fields = self._fields(
            self._post(
                auth_client(farm["admin"]),
                [_row(birth_date="ayer", weight_kg="mucho", purchase_price="")],
            )
        )
        assert fields["birth_date"] == [
            "Campo 'Fecha de nacimiento': 'ayer' no es una fecha válida (formato: YYYY-MM-DD)"
        ]
        assert fields["weight_kg"] == ["Campo 'Peso': 'mucho' no es un número decimal válido"]
        assert fields["purchase_price"] == ["Campo 'Precio' es requerido"]

    def test_empty_weight_is_required(self, farm, auth_client):
        fields = self._fields(self._post(auth_client(farm["admin"]), [_row(weight_kg="")]))
        assert fields["weight_kg"] == ["Campo 'Peso' es requerido"]

    def test_empty_birth_date_is_required(self, farm, auth_client):
        fields = self._fields(self._post(auth_client(farm["admin"]), [_row(birth_date="")]))
        assert fields["birth_date"] == ["Campo 'Fecha de nacimiento' es requerido"]

    def test_wrong_type_on_text_field(self, farm, auth_client):
        fields = self._fields(self._post(auth_client(farm["admin"]), [_row(name=["x"])]))
        assert fields["name"] == ["Campo 'Nombre': tipo de dato incorrecto"]

    def test_other_validator_messages_pass_through(self, farm, auth_client):
        fields = self._fields(self._post(auth_client(farm["admin"]), [_row(code="X" * 60)]))
        assert fields["code"][0].startswith("Campo 'Código': ")

    def test_code_already_in_the_farm_and_duplicated_in_the_file(self, farm, auth_client):
        _animal(farm["tenant"], "OLD-1")
        response = self._post(
            auth_client(farm["admin"]),
            [_row("OLD-1"), _row("DUP"), _row("DUP")],
        )
        assert response.status_code == 400
        assert response.data["error_rows"] == [1, 2, 3]
        errors = {e["row"]: e["fields"]["code"][0] for e in response.data["errors"]}
        assert errors[1] == "Campo 'Código': 'OLD-1' ya existe"
        assert errors[2] == "Campo 'Código': 'DUP' está duplicado en el archivo"
        assert Animal.objects.filter(code="DUP").count() == 0

    def test_operator_cannot_import(self, farm, auth_client):
        response = self._post(auth_client(farm["operator"]), [_row()])
        assert response.status_code == 403
        assert not Animal.objects.filter(code="IMP-1").exists()


class TestAnimalHealthView:
    def test_lists_vaccinations_and_upcoming_boosters(self, farm, auth_client):
        tenant = farm["tenant"]
        cow = _animal(tenant, "H-1", name="Lola")
        today = timezone.localdate()
        common = {"tenant": tenant, "animal": cow, "applied_at": timezone.now()}
        VaccineRecord.objects.create(
            vaccine_name="Aftosa",
            expires_at=today + timedelta(days=10),
            responsible=farm["operator"],
            **common,
        )
        VaccineRecord.objects.create(
            vaccine_name="Rabia",
            expires_at=today + timedelta(days=10),
            next_dose_applied=True,
            **common,
        )
        VaccineRecord.objects.create(
            vaccine_name="Carbón", expires_at=today + timedelta(days=90), **common
        )

        response = auth_client(farm["readonly"]).get(f"{ANIMALS_URL}{cow.pk}/health/")
        assert response.status_code == 200
        assert response.data["animal_id"] == "H-1"
        assert response.data["name"] == "Lola"
        assert len(response.data["vaccinations"]) == 3
        assert response.data["upcoming_boosters"] == [{"vaccine": "Aftosa", "days_until": 10}]
        by_name = {v["vaccine"]: v for v in response.data["vaccinations"]}
        assert by_name["Aftosa"]["veterinarian"] == farm["operator"].full_name
        assert by_name["Carbón"]["veterinarian"] is None

    def test_other_tenant_or_deleted_animal_is_404(self, farm, two_tenants, auth_client):
        _, tenant_b = two_tenants
        foreign = _animal(tenant_b, "B-9")
        deleted = _animal(farm["tenant"], "D-1")
        deleted.soft_delete()
        client = auth_client(farm["admin"])
        for animal in (foreign, deleted):
            response = client.get(f"{ANIMALS_URL}{animal.pk}/health/")
            assert response.status_code == 404
            assert response.data["detail"] == "Animal no encontrado."


class TestBulkDelete:
    def test_soft_deletes_all_requested(self, farm, auth_client):
        a = _animal(farm["tenant"], "BD-1")
        b = _animal(farm["tenant"], "BD-2")
        response = auth_client(farm["admin"]).post(
            BULK_DELETE_URL, {"ids": [str(a.pk), str(b.pk)]}, format="json"
        )
        assert response.status_code == 200
        assert response.data["deleted_count"] == 2
        assert Animal.objects.filter(deleted_at__isnull=True, code__startswith="BD").count() == 0

    @pytest.mark.parametrize("ids", [None, [], "abc"])
    def test_requires_a_non_empty_list(self, farm, auth_client, ids):
        response = auth_client(farm["admin"]).post(BULK_DELETE_URL, {"ids": ids}, format="json")
        assert response.status_code == 400
        assert response.data["errors"]["ids"] == ["Se requiere una lista de IDs no vacía."]

    def test_foreign_id_aborts_everything(self, farm, two_tenants, auth_client):
        _, tenant_b = two_tenants
        mine = _animal(farm["tenant"], "BD-3")
        foreign = _animal(tenant_b, "BD-4")
        response = auth_client(farm["admin"]).post(
            BULK_DELETE_URL, {"ids": [str(mine.pk), str(foreign.pk)]}, format="json"
        )
        assert response.status_code == 400
        assert str(foreign.pk) in response.data["errors"]["ids"][0]
        mine.refresh_from_db()
        foreign.refresh_from_db()
        assert mine.deleted_at is None and foreign.deleted_at is None

    def test_operator_cannot_bulk_delete(self, farm, auth_client):
        a = _animal(farm["tenant"], "BD-5")
        response = auth_client(farm["operator"]).post(
            BULK_DELETE_URL, {"ids": [str(a.pk)]}, format="json"
        )
        assert response.status_code == 403
        a.refresh_from_db()
        assert a.deleted_at is None


class TestFailClosedWithoutTenant:
    """The middleware answers 401 before a tenant-less request reaches these
    views; the views still refuse on their own."""

    def _call(self, view, request, user, **kwargs):
        force_authenticate(request, user=user)
        request.tenant = None
        return view(request, **kwargs)

    def test_list_import_health_and_bulk_delete(self, farm):
        factory = APIRequestFactory()
        admin = farm["admin"]
        cow = _animal(farm["tenant"], "T-1")
        cases = [
            (AnimalViewSet.as_view({"get": "list"}), factory.get(ANIMALS_URL), {}),
            (
                AnimalViewSet.as_view({"post": "bulk_import"}),
                factory.post(IMPORT_URL, {"records": [_row()]}, format="json"),
                {},
            ),
            (AnimalHealthView.as_view(), factory.get("/"), {"pk": cow.pk}),
            (BulkDeleteAnimalView.as_view(), factory.post("/", {"ids": []}, format="json"), {}),
        ]
        for view, request, kwargs in cases:
            response = self._call(view, request, admin, **kwargs)
            assert response.status_code == 403
            assert str(response.data["detail"]) == "Tenant no identificado."

    def test_create_without_tenant_writes_nothing(self, farm):
        sede = Facility.objects.create(tenant=farm["tenant"], name="Sede")
        request = APIRequestFactory().post(
            ANIMALS_URL,
            {
                "code": "T-2",
                "facility": str(sede.pk),
                "name": "X",
                "type": "bovino",
                "breed": "x",
                "birth_date": "2020-01-01",
                "weight_kg": "1",
                "location": "x",
                "purchase_price": "0",
                "acquired_at": "2020-01-01",
            },
            format="json",
        )
        response = self._call(AnimalViewSet.as_view({"post": "create"}), request, farm["admin"])
        # Without a tenant no facility resolves, so the field refuses before the view.
        assert response.status_code == 400
        assert "facility" in response.data["errors"]
        assert not Animal.objects.filter(code="T-2").exists()


def test_animal_string_shows_code_and_name(farm):
    animal = _animal(farm["tenant"], "S-1", name="Estrella")
    assert str(animal).startswith("S-1")
    assert str(animal).endswith("Estrella")
