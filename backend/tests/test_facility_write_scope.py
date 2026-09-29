"""Escrituras REST y `UserFacilityPermission`.

Los listados ya recortaban por sede permitida, pero el campo `facility` de los
serializers solo se acotaba por tenant: un usuario asignado a la sede A podía
crear un registro en la B, o mover uno suyo a la B, sin más que mandar su id.
Estos tests fijan la regla de escritura en los dos sentidos: quien no tiene
filas de permiso escribe en cualquier sede del tenant, y quien las tiene solo
en las suyas.

Decisiones que cubren estos tests:

- Una sede fuera de las permitidas es un 400 por campo (`errors.facility`, o
  `errors.animal` en vacunas, que heredan la sede del animal).
- Crear o dejar un registro sin sede se admite también a un usuario acotado,
  igual que en `/sync/`: el registro queda en el consolidado, sin tocar otra sede.
- Editar un registro de una sede que el usuario no ve es un 404: el queryset ya
  lo oculta, así que el serializer ni llega a correr.
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.fields import TenantScopedPrimaryKeyRelatedField
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility, UserFacilityPermission
from facilities.serializers import UserFacilityPermissionSerializer
from facilities.services import ANIMAL_FACILITY_NOT_PERMITTED_MSG, FACILITY_NOT_PERMITTED_MSG
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

ANIMALS_URL = "/api/v1/animals/"
CROPS_URL = "/api/v1/crops/"
BATCHES_URL = "/api/v1/production/batches/"
SUPPLIES_URL = "/api/v1/inventory/supplies/"
TOOLS_URL = "/api/v1/inventory/tools/"
VACCINES_URL = "/api/v1/health/vaccines/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _animal(tenant, code, facility=None):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal("1000.00"),
        facility=facility,
    )


def _crop(tenant, code, facility=None):
    return Crop.objects.create(
        tenant=tenant,
        code=code,
        type="cacao",
        variety="Criollo",
        area_hectares=Decimal("2.00"),
        planting_date=date(2025, 3, 1),
        facility=facility,
    )


def _batch(tenant, code, facility=None):
    return ProductionBatch.objects.create(
        tenant=tenant,
        batch_code=code,
        product_type="leche",
        quantity=Decimal("100.00"),
        unit="L",
        sale_price=Decimal("5.00"),
        date=date(2026, 1, 10),
        facility=facility,
    )


def _supply(tenant, code, facility=None):
    return Supply.objects.create(
        tenant=tenant,
        code=code,
        name=f"Insumo {code}",
        category="alimento",
        quantity=Decimal("10.00"),
        min_quantity=Decimal("1.00"),
        unit="kg",
        unit_cost=Decimal("2.00"),
        facility=facility,
    )


def _tool(tenant, code, facility=None):
    return Tool.objects.create(
        tenant=tenant,
        code=code,
        name=f"Herramienta {code}",
        purchase_cost=Decimal("50.00"),
        facility=facility,
    )


def _animal_body(code, **extra):
    return {
        "code": code,
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-03-01",
        "weight_kg": "400.00",
        "location": "establo",
        "purchase_price": "1500000.00",
        **extra,
    }


def _crop_body(code, **extra):
    return {
        "code": code,
        "type": "cacao",
        "variety": "Criollo",
        "area_hectares": "2.00",
        "planting_date": "2025-03-01",
        **extra,
    }


def _batch_body(code, **extra):
    # `batch_code` lo genera el servidor: el código solo sirve a los demás módulos.
    return {
        "date": "2026-01-10",
        "product_type": "leche",
        "quantity": "10.00",
        "unit": "L",
        **extra,
    }


def _supply_body(code, **extra):
    return {
        "code": code,
        "name": f"Insumo {code}",
        "category": "alimento",
        "quantity": "10.00",
        "min_quantity": "1.00",
        "unit": "kg",
        "unit_cost": "2.00",
        **extra,
    }


def _tool_body(code, **extra):
    return {"code": code, "name": f"Herramienta {code}", "purchase_cost": "50.00", **extra}


# Un módulo por fila: URL, cómo armar el POST, cómo crear un registro existente,
# el modelo (para contar y releer) y un campo inocuo que el PATCH puede tocar.
MODULES = {
    "animals": (ANIMALS_URL, _animal_body, _animal, Animal, {"name": "Renombrado"}),
    "crops": (CROPS_URL, _crop_body, _crop, Crop, {"variety": "Trinitario"}),
    "batches": (BATCHES_URL, _batch_body, _batch, ProductionBatch, {"notes": "Nota nueva"}),
    "supplies": (SUPPLIES_URL, _supply_body, _supply, Supply, {"name": "Renombrado"}),
    "tools": (TOOLS_URL, _tool_body, _tool, Tool, {"name": "Renombrada"}),
}

module = pytest.mark.parametrize("name", list(MODULES))


@pytest.fixture
def world(db):
    """Tenant con dos sedes, un usuario acotado a la A, un admin sin filas y
    otro tenant con su propia sede."""
    tenant = Tenant.objects.create(name="Finca Dos Sedes", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")

    boss = User.objects.create_user(
        email="boss@dos.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    scoped = User.objects.create_user(
        email="scoped@dos.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)

    other = Tenant.objects.create(name="Otra Finca", plan="enterprise")
    alien = Facility.objects.create(tenant=other, name="Sede Ajena")
    return {"tenant": tenant, "a": a, "b": b, "boss": boss, "scoped": scoped, "alien": alien}


def _post(user, name, facility, code="NUEVO-1"):
    url, body, *_ = MODULES[name]
    extra = {} if facility is None else {"facility": str(facility.id)}
    return _api(user).post(url, body(code, **extra), format="json")


@pytest.mark.django_db
class TestScopedUserCreates:
    @module
    def test_creates_in_a_permitted_facility(self, world, name):
        resp = _post(world["scoped"], name, world["a"])
        assert resp.status_code == 201, resp.data
        assert str(resp.data["facility"]) == str(world["a"].id)

    @module
    def test_cannot_create_in_a_facility_they_lack(self, world, name):
        model = MODULES[name][3]
        resp = _post(world["scoped"], name, world["b"])
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]
        assert model.objects.count() == 0

    @module
    def test_an_admin_scoped_by_rows_is_restricted_like_any_other_user(self, world, name):
        """El recorte no mira el rol, igual que en las lecturas: lo activa tener
        alguna fila de permiso."""
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        assert _post(world["boss"], name, world["a"]).status_code == 201
        resp = _post(world["boss"], name, world["b"], code="NUEVO-2")
        assert resp.status_code == 400
        assert "facility" in resp.data["errors"]

    @module
    def test_a_facility_from_another_tenant_is_still_rejected(self, world, name):
        resp = _post(world["scoped"], name, world["alien"])
        assert resp.status_code == 400
        assert "facility" in resp.data["errors"]
        # Mismo rechazo de tenant que ya existía, no el de "sede no permitida".
        assert resp.data["errors"]["facility"] != [FACILITY_NOT_PERMITTED_MSG]

    @module
    def test_creating_without_a_facility_is_admitted_like_in_sync(self, world, name):
        """Decisión: sin sede el registro queda en el consolidado. No toca datos
        de otra sede y `/sync/` ya lo admite, así que REST se alinea con él."""
        model = MODULES[name][3]
        resp = _post(world["scoped"], name, None)
        assert resp.status_code == 201, resp.data
        assert resp.data["facility"] is None
        assert model.objects.get().facility_id is None

    @module
    def test_creating_with_a_null_facility_is_admitted(self, world, name):
        url, body, *_ = MODULES[name]
        resp = _api(world["scoped"]).post(url, body("NUEVO-N", facility=None), format="json")
        assert resp.status_code == 201, resp.data
        assert resp.data["facility"] is None


@pytest.mark.django_db
class TestScopedUserEdits:
    @module
    def test_edits_a_record_of_their_facility(self, world, name):
        url, _, make, model, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).patch(f"{url}{record.pk}/", patch, format="json")
        assert resp.status_code == 200, resp.data

    @module
    def test_resending_the_same_facility_is_fine(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["a"].id)}, format="json"
        )
        assert resp.status_code == 200, resp.data

    @module
    def test_cannot_move_their_record_to_a_facility_they_lack(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["b"].id)}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["errors"]["facility"] == [FACILITY_NOT_PERMITTED_MSG]
        record.refresh_from_db()
        assert record.facility_id == world["a"].id

    @module
    def test_put_cannot_move_it_either(self, world, name):
        url, body, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["scoped"]).put(
            f"{url}{record.pk}/", body("EXISTE-1", facility=str(world["b"].id)), format="json"
        )
        assert resp.status_code == 400
        assert "facility" in resp.data["errors"]
        record.refresh_from_db()
        assert record.facility_id == world["a"].id

    @module
    def test_cannot_edit_a_record_of_a_facility_they_lack(self, world, name):
        """El queryset ya lo oculta: 404, y el serializer ni llega a correr."""
        url, _, make, model, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-B", facility=world["b"])
        client = _api(world["scoped"])

        assert client.patch(f"{url}{record.pk}/", patch, format="json").status_code == 404
        assert client.put(f"{url}{record.pk}/", patch, format="json").status_code == 404
        # Ni siquiera trayéndolo a su propia sede.
        move = {"facility": str(world["a"].id)}
        assert client.patch(f"{url}{record.pk}/", move, format="json").status_code == 404
        record.refresh_from_db()
        assert record.facility_id == world["b"].id

    @module
    def test_cannot_edit_a_record_without_facility(self, world, name):
        url, _, make, _, patch = MODULES[name]
        record = make(world["tenant"], "EXISTE-S", facility=None)
        resp = _api(world["scoped"]).patch(f"{url}{record.pk}/", patch, format="json")
        assert resp.status_code == 404


@pytest.mark.django_db
class TestUnscopedUserWritesEverywhere:
    """Sin filas de permiso nada cambia: es el caso normal y no debe regresionar."""

    @module
    def test_admin_creates_in_both_facilities(self, world, name):
        assert _post(world["boss"], name, world["a"], code="NUEVO-A").status_code == 201
        assert _post(world["boss"], name, world["b"], code="NUEVO-B").status_code == 201

    @module
    def test_admin_moves_a_record_between_facilities(self, world, name):
        url, _, make, *_ = MODULES[name]
        record = make(world["tenant"], "EXISTE-1", facility=world["a"])
        resp = _api(world["boss"]).patch(
            f"{url}{record.pk}/", {"facility": str(world["b"].id)}, format="json"
        )
        assert resp.status_code == 200, resp.data
        record.refresh_from_db()
        assert record.facility_id == world["b"].id

    @module
    def test_a_permission_of_another_user_does_not_restrict_this_one(self, world, name):
        """La restricción es por usuario: las filas de `scoped` no tocan a `boss`."""
        assert UserFacilityPermission.objects.filter(user=world["scoped"]).exists()
        assert _post(world["boss"], name, world["b"], code="NUEVO-B").status_code == 201


@pytest.mark.django_db
class TestPermissionOnSeveralFacilities:
    @module
    def test_writes_in_each_assigned_facility_but_not_in_the_rest(self, world, name):
        tenant = world["tenant"]
        c = Facility.objects.create(tenant=tenant, name="Sede C")
        UserFacilityPermission.objects.create(tenant=tenant, user=world["scoped"], facility=c)

        assert _post(world["scoped"], name, world["a"], code="NUEVO-A").status_code == 201
        assert _post(world["scoped"], name, c, code="NUEVO-C").status_code == 201
        assert _post(world["scoped"], name, world["b"], code="NUEVO-B").status_code == 400


# ── Vacunas: la sede es la del animal ───────────────────────────────────────


def _vaccine_body(animal, **extra):
    return {
        "animal": str(animal.pk),
        "vaccine_name": "Aftosa",
        "applied_at": "2026-01-10",
        "expires_at": "2027-01-10",
        **extra,
    }


def _vaccine(tenant, animal):
    return VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name="Aftosa",
        applied_at="2026-01-10T10:00:00Z",
        expires_at=date(2027, 1, 10),
    )


@pytest.fixture
def herd(world):
    tenant = world["tenant"]
    return {
        "in_a": _animal(tenant, "AN-A", facility=world["a"]),
        "in_b": _animal(tenant, "AN-B", facility=world["b"]),
        "loose": _animal(tenant, "AN-SIN", facility=None),
    }


@pytest.mark.django_db
class TestVaccinesInheritTheAnimalFacility:
    def test_vaccinates_an_animal_of_their_facility(self, world, herd):
        resp = _api(world["scoped"]).post(VACCINES_URL, _vaccine_body(herd["in_a"]), format="json")
        assert resp.status_code == 201, resp.data

    def test_cannot_vaccinate_an_animal_of_a_facility_they_lack(self, world, herd):
        resp = _api(world["scoped"]).post(VACCINES_URL, _vaccine_body(herd["in_b"]), format="json")
        assert resp.status_code == 400
        assert resp.data["errors"]["animal"] == [ANIMAL_FACILITY_NOT_PERMITTED_MSG]
        assert VaccineRecord.objects.count() == 0

    def test_cannot_vaccinate_an_animal_without_facility(self, world, herd):
        """A diferencia de crear un registro sin sede, aquí el animal ya existe y
        es del consolidado, que un usuario acotado no ve (su listado lo oculta)."""
        resp = _api(world["scoped"]).post(VACCINES_URL, _vaccine_body(herd["loose"]), format="json")
        assert resp.status_code == 400
        assert resp.data["errors"]["animal"] == [ANIMAL_FACILITY_NOT_PERMITTED_MSG]

    def test_cannot_repoint_their_record_to_an_animal_of_another_facility(self, world, herd):
        record = _vaccine(world["tenant"], herd["in_a"])
        resp = _api(world["scoped"]).patch(
            f"{VACCINES_URL}{record.pk}/", {"animal": str(herd["in_b"].pk)}, format="json"
        )
        assert resp.status_code == 400
        assert "animal" in resp.data["errors"]
        record.refresh_from_db()
        assert record.animal_id == herd["in_a"].pk

    def test_cannot_edit_the_record_of_an_animal_in_another_facility(self, world, herd):
        record = _vaccine(world["tenant"], herd["in_b"])
        resp = _api(world["scoped"]).patch(
            f"{VACCINES_URL}{record.pk}/", {"vaccine_name": "Otra"}, format="json"
        )
        assert resp.status_code == 404

    def test_edits_the_record_of_an_animal_in_their_facility(self, world, herd):
        record = _vaccine(world["tenant"], herd["in_a"])
        resp = _api(world["scoped"]).patch(
            f"{VACCINES_URL}{record.pk}/", {"vaccine_name": "Otra"}, format="json"
        )
        assert resp.status_code == 200, resp.data

    def test_unscoped_admin_vaccinates_any_animal(self, world, herd):
        client = _api(world["boss"])
        for animal in herd.values():
            resp = client.post(VACCINES_URL, _vaccine_body(animal), format="json")
            assert resp.status_code == 201, resp.data


# ── Importes: cada fila pasa por el mismo serializer ────────────────────────


@pytest.mark.django_db
class TestBulkImportRespectsFacilityScope:
    def test_production_import_rejects_the_row_of_a_facility_they_lack(self, world):
        """`production` reporta por fila y conserva las válidas: una fila con sede
        no permitida se trata como cualquier otra fila inválida."""
        a, b = str(world["a"].id), str(world["b"].id)
        records = [
            _batch_body("x", facility=a),
            _batch_body("x", facility=b),
            _batch_body("x"),
        ]
        resp = _api(world["boss"]).post(
            BATCHES_URL + "import/", {"records": records}, format="json"
        )
        # Admin sin filas: las tres entran, es el contrato de siempre.
        assert resp.status_code == 201
        assert resp.data["created"] == 3
        assert resp.data["errors"] == []

        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        ProductionBatch.objects.all().delete()
        resp = _api(world["boss"]).post(
            BATCHES_URL + "import/", {"records": records}, format="json"
        )
        assert resp.status_code == 201
        assert resp.data["created"] == 2
        assert resp.data["total"] == 3
        assert [e["row"] for e in resp.data["errors"]] == [2]
        assert resp.data["errors"][0]["detail"] == FACILITY_NOT_PERMITTED_MSG
        assert set(ProductionBatch.objects.values_list("facility_id", flat=True)) == {
            world["a"].id,
            None,
        }

    def test_production_import_with_only_forbidden_rows_creates_nothing(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        records = [_batch_body("x", facility=str(world["b"].id))]
        resp = _api(world["boss"]).post(
            BATCHES_URL + "import/", {"records": records}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["created"] == 0
        assert resp.data["errors"][0]["row"] == 1
        assert ProductionBatch.objects.count() == 0

    def test_animal_import_is_all_or_nothing_and_names_the_field(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        records = [
            _animal_body("IMP-1", facility=str(world["a"].id)),
            _animal_body("IMP-2", facility=str(world["b"].id)),
        ]
        resp = _api(world["boss"]).post(
            ANIMALS_URL + "import/", {"records": records}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["status"] == "VALIDATION_FAILED"
        assert resp.data["error_rows"] == [2]
        # El texto de sede no permitida, no el "tipo de dato incorrecto" genérico.
        assert resp.data["errors"][0]["fields"]["facility"] == [
            f"Campo 'facility': {FACILITY_NOT_PERMITTED_MSG}"
        ]
        assert Animal.objects.count() == 0

    def test_crop_import_rejects_the_file_when_a_row_has_a_forbidden_facility(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        records = [
            _crop_body("IMP-1", facility=str(world["a"].id)),
            _crop_body("IMP-2", facility=str(world["b"].id)),
        ]
        resp = _api(world["boss"]).post(CROPS_URL + "import/", {"records": records}, format="json")
        assert resp.status_code == 400
        assert resp.data["error_rows"] == [2]
        assert Crop.objects.count() == 0

    def test_supply_and_tool_imports_reject_the_forbidden_row(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        for url, body in ((SUPPLIES_URL, _supply_body), (TOOLS_URL, _tool_body)):
            records = [
                body("IMP-1", facility=str(world["a"].id)),
                body("IMP-2", facility=str(world["b"].id)),
            ]
            resp = _api(world["boss"]).post(url + "import/", {"records": records}, format="json")
            assert resp.status_code == 201
            assert resp.data["created"] == 1
            assert [e["row"] for e in resp.data["errors"]] == [2]


# ── Serializer de permisos: mismas respuestas con el campo acotado por tenant ─


PERMISSIONS_URL = "/api/v1/facilities/permissions/"
NOT_IN_TENANT = "No pertenece a tu tenant."


@pytest.mark.django_db
class TestPermissionSerializerAnswersAsBefore:
    """`UserFacilityPermissionSerializer` pasó de `PrimaryKeyRelatedField` más
    validación manual a `TenantScopedPrimaryKeyRelatedField`. Los códigos y
    textos de error que ve el cliente no cambian."""

    def _post(self, world, **body):
        return _api(world["boss"]).post(PERMISSIONS_URL, body, format="json")

    def test_fields_are_tenant_scoped(self):
        fields = UserFacilityPermissionSerializer().fields
        assert isinstance(fields["user"], TenantScopedPrimaryKeyRelatedField)
        assert isinstance(fields["facility"], TenantScopedPrimaryKeyRelatedField)

    def test_assigns_a_facility_of_the_tenant(self, world):
        member = User.objects.create_user(
            email="m@dos.com", password="pass1234", tenant=world["tenant"], role=User.Role.OPERATOR
        )
        resp = self._post(world, user=str(member.id), facility=str(world["b"].id))
        assert resp.status_code == 201
        assert UserFacilityPermission.objects.filter(user=member, facility=world["b"]).exists()

    def test_a_facility_of_another_tenant_is_refused_with_the_same_text(self, world):
        member = User.objects.create_user(
            email="m@dos.com", password="pass1234", tenant=world["tenant"], role=User.Role.OPERATOR
        )
        resp = self._post(world, user=str(member.id), facility=str(world["alien"].id))
        assert resp.status_code == 400
        assert resp.data["errors"] == {"facility": [NOT_IN_TENANT]}

    def test_a_user_of_another_tenant_is_refused_with_the_same_text(self, world):
        stranger = User.objects.create_user(
            email="x@otra.com",
            password="pass1234",
            tenant=world["alien"].tenant,
            role=User.Role.OPERATOR,
        )
        resp = self._post(world, user=str(stranger.id), facility=str(world["a"].id))
        assert resp.status_code == 400
        assert resp.data["errors"] == {"user": [NOT_IN_TENANT]}

    def test_a_facility_that_does_not_exist_is_indistinguishable_from_a_foreign_one(self, world):
        """El campo acotado no revela si el pk existe en otro tenant: los dos
        casos responden igual."""
        resp = self._post(world, user=str(world["scoped"].id), facility=str(uuid.uuid4()))
        assert resp.status_code == 400
        assert resp.data["errors"] == {"facility": [NOT_IN_TENANT]}

    def test_missing_fields_are_required(self, world):
        resp = self._post(world)
        assert resp.status_code == 400
        assert set(resp.data["errors"]) == {"user", "facility"}

    def test_a_null_facility_is_refused(self, world):
        resp = self._post(world, user=str(world["scoped"].id), facility=None)
        assert resp.status_code == 400
        assert "facility" in resp.data["errors"]

    def test_a_repeated_assignment_is_refused(self, world):
        resp = self._post(world, user=str(world["scoped"].id), facility=str(world["a"].id))
        assert resp.status_code == 400
        assert resp.data["detail"] == "Los campos user, facility deben formar un conjunto único."


@pytest.mark.django_db
class TestVaccineImportRespectsFacilityScope:
    def test_a_row_for_an_animal_of_a_facility_they_lack_fails_the_file(self, world, herd):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )
        row = {"vaccine_name": "Aftosa", "applied_at": "2026-01-10", "expires_at": "2027-01-10"}
        records = [{**row, "animal_code": "AN-A"}, {**row, "animal_code": "AN-B"}]
        resp = _api(world["boss"]).post(
            VACCINES_URL + "import/", {"records": records}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["error_rows"] == [2]
        assert resp.data["errors"][0]["fields"]["animal"] == [
            f"Campo 'Animal': {ANIMAL_FACILITY_NOT_PERMITTED_MSG}"
        ]
        assert VaccineRecord.objects.count() == 0

    def test_an_unscoped_admin_imports_for_any_animal(self, world, herd):
        row = {"vaccine_name": "Aftosa", "applied_at": "2026-01-10", "expires_at": "2027-01-10"}
        records = [{**row, "animal_code": "AN-A"}, {**row, "animal_code": "AN-B"}]
        resp = _api(world["boss"]).post(
            VACCINES_URL + "import/", {"records": records}, format="json"
        )
        assert resp.status_code == 201, resp.data
        assert VaccineRecord.objects.count() == 2
