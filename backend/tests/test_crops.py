"""Crop CRUD, tenant isolation, role permissions, filters and CSV import."""

import importlib
from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility

CROPS_URL = "/api/v1/crops/"
IMPORT_URL = "/api/v1/crops/import/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.fixture
def tenant_admin(db):
    tenant = Tenant.objects.create(name="FincaCultivos")
    admin = User.objects.create_user(
        email="admin@cultivos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, admin


def _payload(code="CUL-001", **overrides):
    payload = {
        "code": code,
        "type": "frutales",
        "variety": "Hartón",
        "area_hectares": "2.50",
        "planting_date": "2025-01-15",
        "status": "activo",
    }
    payload.update(overrides)
    return payload


def _make_crop(tenant, code, **kwargs):
    defaults = {
        "type": "bebidas",
        "variety": "CCN-51",
        "area_hectares": Decimal("1.00"),
        "planting_date": date(2025, 1, 15),
        "status": "activo",
    }
    defaults.update(kwargs)
    return Crop.objects.create(tenant=tenant, code=code, **defaults)


# ── CRUD ──────────────────────────────────────────────────────────────────────


def test_admin_creates_crop(tenant_admin):
    tenant, admin = tenant_admin
    response = _client(admin).post(CROPS_URL, _payload(), format="json")

    assert response.status_code == 201
    assert response.data["code"] == "CUL-001"
    assert Crop.objects.filter(tenant=tenant, code="CUL-001").exists()


def test_duplicate_code_within_tenant_is_rejected(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001")

    response = _client(admin).post(CROPS_URL, _payload("CUL-001"), format="json")

    assert response.status_code == 400
    assert response.data["errors"]["code"] == [
        "Ya existe un cultivo con este código en esta finca."
    ]


def test_update_to_a_duplicate_code_is_a_400_not_a_500(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001")
    crop = _make_crop(tenant, "CUL-002")
    client = _client(admin)

    response = client.patch(f"{CROPS_URL}{crop.id}/", {"code": "CUL-001"}, format="json")

    assert response.status_code == 400
    assert isinstance(response.data["detail"], str)
    assert response.data["errors"]["code"] == [
        "Ya existe un cultivo con este código en esta finca."
    ]
    crop.refresh_from_db()
    assert crop.code == "CUL-002"
    # La conexión sigue usable después del IntegrityError.
    assert client.get(f"{CROPS_URL}{crop.id}/").status_code == 200


def test_put_to_a_duplicate_code_is_a_400(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001")
    crop = _make_crop(tenant, "CUL-002")

    response = _client(admin).put(f"{CROPS_URL}{crop.id}/", _payload("CUL-001"), format="json")

    assert response.status_code == 400
    assert "code" in response.data["errors"]


def test_update_to_the_code_of_a_soft_deleted_crop_reuses_it(tenant_admin):
    tenant, admin = tenant_admin
    deleted = _make_crop(tenant, "CUL-001")
    deleted.soft_delete()
    crop = _make_crop(tenant, "CUL-002")

    response = _client(admin).patch(f"{CROPS_URL}{crop.id}/", {"code": "CUL-001"}, format="json")

    assert response.status_code == 200
    crop.refresh_from_db()
    assert crop.code == "CUL-001"


def test_update_keeping_its_own_code_still_works(tenant_admin):
    tenant, admin = tenant_admin
    crop = _make_crop(tenant, "CUL-001")

    response = _client(admin).patch(
        f"{CROPS_URL}{crop.id}/", {"code": "CUL-001", "variety": "Dominico"}, format="json"
    )

    assert response.status_code == 200
    crop.refresh_from_db()
    assert crop.variety == "Dominico"


def test_code_of_another_tenant_does_not_block_an_update(tenant_admin):
    tenant, admin = tenant_admin
    other = Tenant.objects.create(name="Otra finca")
    _make_crop(other, "CUL-001")
    crop = _make_crop(tenant, "CUL-002")

    response = _client(admin).patch(f"{CROPS_URL}{crop.id}/", {"code": "CUL-001"}, format="json")

    assert response.status_code == 200
    crop.refresh_from_db()
    assert crop.code == "CUL-001"


def test_planting_date_cannot_be_in_the_future(tenant_admin):
    _, admin = tenant_admin
    future = (date.today().replace(year=date.today().year + 1)).isoformat()

    response = _client(admin).post(CROPS_URL, _payload(planting_date=future), format="json")

    assert response.status_code == 400


def test_area_must_be_positive(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).post(CROPS_URL, _payload(area_hectares="0"), format="json")

    assert response.status_code == 400


def test_delete_is_soft(tenant_admin):
    tenant, admin = tenant_admin
    crop = _make_crop(tenant, "CUL-001")

    response = _client(admin).delete(f"{CROPS_URL}{crop.id}/")

    assert response.status_code == 204
    crop.refresh_from_db()
    assert crop.deleted_at is not None
    assert _client(admin).get(CROPS_URL).data == []


# ── Aislamiento y permisos ────────────────────────────────────────────────────


def test_crops_of_another_tenant_are_invisible(tenant_admin):
    _, admin = tenant_admin
    other = Tenant.objects.create(name="Otra finca")
    _make_crop(other, "AJENO-001")

    response = _client(admin).get(CROPS_URL)

    assert response.status_code == 200
    assert response.data == []


def test_readonly_can_list_but_not_create(tenant_admin):
    tenant, _ = tenant_admin
    readonly = User.objects.create_user(
        email="readonly@cultivos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.READONLY,
    )

    assert _client(readonly).get(CROPS_URL).status_code == 200
    assert _client(readonly).post(CROPS_URL, _payload(), format="json").status_code == 403


def test_operator_creates_but_cannot_delete(tenant_admin):
    tenant, _ = tenant_admin
    operator = User.objects.create_user(
        email="operator@cultivos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )
    crop = _make_crop(tenant, "CUL-001")

    assert _client(operator).post(CROPS_URL, _payload("CUL-002"), format="json").status_code == 201
    assert _client(operator).delete(f"{CROPS_URL}{crop.id}/").status_code == 403


def test_semilla_plan_has_access(tenant_admin):
    """Cultivos entra desde el plan más bajo: la landing lo vende sin condición."""
    tenant, _ = tenant_admin
    semilla = User.objects.create_user(
        email="semilla@cultivos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )

    assert _client(semilla).get(CROPS_URL).status_code == 200
    assert _client(semilla).post(CROPS_URL, _payload(), format="json").status_code == 201


# ── Filtros ───────────────────────────────────────────────────────────────────


def test_filter_by_type_and_status(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001", type="frutales", status="activo")
    _make_crop(tenant, "CUL-002", type="bebidas", status="cosechado")

    by_type = _client(admin).get(CROPS_URL, {"type": "frutales"})
    by_status = _client(admin).get(CROPS_URL, {"status": "cosechado"})

    assert [c["code"] for c in by_type.data] == ["CUL-001"]
    assert [c["code"] for c in by_status.data] == ["CUL-002"]


def test_search_matches_code_variety_and_note(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001", variety="Hartón", note="Lote de la ladera norte")
    _make_crop(tenant, "CUL-002", variety="CCN-51", note="")
    _make_crop(tenant, "CUL-003", variety="Otra", note="Ladera sur")

    by_code = _client(admin).get(CROPS_URL, {"search": "CUL-002"})
    by_variety = _client(admin).get(CROPS_URL, {"search": "Hartón"})
    by_note = _client(admin).get(CROPS_URL, {"search": "ladera norte"})

    assert [c["code"] for c in by_code.data] == ["CUL-002"]
    assert [c["code"] for c in by_variety.data] == ["CUL-001"]
    assert [c["code"] for c in by_note.data] == ["CUL-001"]


def test_invalid_type_filter_is_a_400(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).get(CROPS_URL, {"type": "quinoa"})

    assert response.status_code == 400


def test_filter_by_area_range(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001", area_hectares=Decimal("1.00"))
    _make_crop(tenant, "CUL-002", area_hectares=Decimal("5.00"))
    _make_crop(tenant, "CUL-003", area_hectares=Decimal("10.00"))

    response = _client(admin).get(CROPS_URL, {"area_min": "2", "area_max": "8"})

    assert [c["code"] for c in response.data] == ["CUL-002"]


def test_invalid_area_min_is_a_400_not_a_500(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).get(CROPS_URL, {"area_min": "not-a-number"})

    assert response.status_code == 400


def test_invalid_area_max_is_a_400_not_a_500(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).get(CROPS_URL, {"area_max": "not-a-number"})

    assert response.status_code == 400


def test_facility_filter_leaves_out_unassigned_crops(tenant_admin):
    tenant, admin = tenant_admin
    facility = Facility.objects.create(tenant=tenant, name="Sede Norte")
    _make_crop(tenant, "CUL-001", facility=facility)
    _make_crop(tenant, "CUL-002")

    scoped = _client(admin).get(CROPS_URL, {"facility": str(facility.id)})
    consolidated = _client(admin).get(CROPS_URL)

    assert [c["code"] for c in scoped.data] == ["CUL-001"]
    assert len(consolidated.data) == 2


# ── Import ────────────────────────────────────────────────────────────────────


def test_import_creates_every_row(tenant_admin):
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {"records": [_payload("CUL-001"), _payload("CUL-002")]},
        format="json",
    )

    assert response.status_code == 201
    assert response.data["created"] == 2
    assert Crop.objects.filter(tenant=tenant).count() == 2


def test_import_rejects_the_whole_file_when_one_row_fails(tenant_admin):
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {"records": [_payload("CUL-001"), _payload("CUL-002", type="quinoa")]},
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error_rows"] == [2]
    assert Crop.objects.filter(tenant=tenant).count() == 0


def test_import_flags_codes_duplicated_inside_the_file(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {"records": [_payload("CUL-001"), _payload("CUL-001")]},
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error_rows"] == [1, 2]


def test_import_flags_codes_that_already_exist(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001")

    response = _client(admin).post(IMPORT_URL, {"records": [_payload("CUL-001")]}, format="json")

    assert response.status_code == 400
    assert "ya existe" in response.data["errors"][0]["fields"]["code"][0]


def test_import_is_admin_only(tenant_admin):
    tenant, _ = tenant_admin
    operator = User.objects.create_user(
        email="op-import@cultivos.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )

    response = _client(operator).post(IMPORT_URL, {"records": [_payload()]}, format="json")

    assert response.status_code == 403


def test_create_and_filter_hortalizas_type(tenant_admin):
    tenant, admin = tenant_admin
    client = _client(admin)

    created = client.post(CROPS_URL, _payload(code="HOR-001", type="hortalizas"), format="json")
    _make_crop(tenant, "CUL-002", type="bebidas")

    assert created.status_code == 201
    assert created.data["type"] == "hortalizas"
    by_type = client.get(CROPS_URL, {"type": "hortalizas"})
    assert [c["code"] for c in by_type.data] == ["HOR-001"]


def test_unknown_crop_type_is_still_rejected(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).post(CROPS_URL, _payload(type="quinoa"), format="json")

    assert response.status_code == 400


def test_old_species_values_are_no_longer_types(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).post(CROPS_URL, _payload(type="platano"), format="json")

    assert response.status_code == 400
    assert "type" in response.data["errors"]


# ── Categorías, nombre y ubicación ────────────────────────────────────────────


def test_type_choices_are_the_categories():
    assert Crop.Type.choices == [
        ("cereales", "Cereales"),
        ("leguminosas", "Leguminosas de grano"),
        ("hortalizas", "Hortalizas"),
        ("frutales", "Frutales"),
        ("raices", "Raíces y tubérculos"),
        ("oleaginosas", "Oleaginosas"),
        ("bebidas", "Cultivos para bebidas"),
        ("azucareros", "Cultivos azucareros"),
        ("forrajeros", "Forrajeros"),
        ("fibra", "Cultivos para fibra"),
        ("aromaticas", "Aromáticas y medicinales"),
        ("ornamentales", "Ornamentales"),
        ("otro", "Otro"),
    ]


@pytest.mark.parametrize("value", Crop.Type.values)
def test_every_category_can_be_created(tenant_admin, value):
    _, admin = tenant_admin

    response = _client(admin).post(CROPS_URL, _payload(type=value), format="json")

    assert response.status_code == 201, response.data
    assert response.data["type"] == value


def test_name_and_location_are_returned_and_searchable(tenant_admin):
    tenant, admin = tenant_admin
    client = _client(admin)

    created = client.post(
        CROPS_URL, _payload(name="Maíz amarillo", location="Lote 3"), format="json"
    )
    _make_crop(tenant, "CUL-002", name="Yuca", location="Lote 9")

    assert created.status_code == 201, created.data
    assert created.data["name"] == "Maíz amarillo"
    assert created.data["location"] == "Lote 3"
    assert [c["code"] for c in client.get(CROPS_URL, {"search": "amarillo"}).data] == ["CUL-001"]
    assert [c["code"] for c in client.get(CROPS_URL, {"search": "Lote 9"}).data] == ["CUL-002"]


def test_str_prefers_the_name(tenant_admin):
    tenant, _ = tenant_admin

    assert str(_make_crop(tenant, "CUL-001", type="frutales", name="Plátano")) == "CUL-001: Plátano"
    assert str(_make_crop(tenant, "CUL-002", type="frutales")) == "CUL-002: Frutales"


@pytest.mark.no_default_costs
@pytest.mark.parametrize(
    ("field", "message"), [("name", "el nombre"), ("location", "la ubicación")]
)
def test_name_and_location_are_required_on_create(tenant_admin, field, message):
    tenant, admin = tenant_admin
    body = _payload(name="Plátano", location="Lote 1", planting_cost="0", maintenance_cost="0")
    client = _client(admin)

    missing = client.post(CROPS_URL, {k: v for k, v in body.items() if k != field}, format="json")
    blank = client.post(CROPS_URL, {**body, field: "  "}, format="json")

    assert missing.status_code == 400
    assert missing.data["errors"][field] == [f"Campo obligatorio: {message}."]
    assert blank.status_code == 400
    assert field in blank.data["errors"]
    assert not Crop.objects.filter(tenant=tenant).exists()


@pytest.mark.no_default_costs
def test_legacy_crop_without_name_or_location_stays_editable(tenant_admin):
    tenant, admin = tenant_admin
    crop = _make_crop(tenant, "PLA-001", type="frutales")

    response = _client(admin).patch(
        f"{CROPS_URL}{crop.id}/",
        {"close_reason": "cosecha_final", "closed_at": "2025-06-01"},
        format="json",
    )

    assert response.status_code == 200, response.data
    crop.refresh_from_db()
    assert crop.status == "cosechado"
    assert crop.name == "" and crop.location == ""


@pytest.mark.no_default_costs
def test_a_name_that_exists_cannot_be_emptied(tenant_admin):
    tenant, admin = tenant_admin
    crop = _make_crop(tenant, "CUL-001", name="Plátano", location="Lote 1")

    response = _client(admin).patch(f"{CROPS_URL}{crop.id}/", {"name": ""}, format="json")

    assert response.status_code == 400
    assert "name" in response.data["errors"]


def test_data_migration_maps_the_old_types(tenant_admin):
    from django.apps import apps as django_apps

    migration = importlib.import_module("crops.migrations.0005_map_legacy_crop_types")
    tenant, _ = tenant_admin
    old = {
        "PLA-001": "platano",
        "CAC-001": "cacao",
        "MAI-001": "maiz",
        "CAF-001": "cafe",
        "HOR-001": "hortalizas",
        "OTR-001": "otro",
    }
    for code, legacy in old.items():
        _make_crop(tenant, code)
        Crop.objects.filter(code=code).update(type=legacy)
    deleted = _make_crop(tenant, "PLA-002")
    Crop.objects.filter(pk=deleted.pk).update(type="platano", deleted_at="2025-01-01T00:00:00Z")

    migration.forwards(django_apps, None)

    rows = {c.code: (c.type, c.name, c.location) for c in Crop.objects.filter(tenant=tenant)}
    assert rows == {
        "PLA-001": ("frutales", "Plátano", ""),
        "CAC-001": ("bebidas", "Cacao", ""),
        "MAI-001": ("cereales", "Maíz", ""),
        "CAF-001": ("bebidas", "Café", ""),
        "HOR-001": ("hortalizas", "Hortalizas", ""),
        "OTR-001": ("otro", "Otro", ""),
        "PLA-002": ("frutales", "Plátano", ""),
    }

    migration.backwards(django_apps, None)

    back = dict(Crop.objects.filter(tenant=tenant).values_list("code", "type"))
    assert back == {**old, "PLA-002": "platano"}


# ── Import con categorías y etiquetas anteriores ──────────────────────────────


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("cereales", "cereales"),
        ("Raíces y tubérculos", "raices"),
        ("raices y tuberculos", "raices"),
        ("CULTIVOS PARA BEBIDAS", "bebidas"),
        ("Aromaticas y medicinales", "aromaticas"),
        ("Leguminosas de grano", "leguminosas"),
    ],
)
def test_import_accepts_category_value_or_label(tenant_admin, cell, expected):
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL,
        {"records": [_payload(type=cell, name="Algo", location="Lote 2")]},
        format="json",
    )

    assert response.status_code == 201, response.data
    crop = Crop.objects.get(tenant=tenant)
    assert (crop.type, crop.name, crop.location) == (expected, "Algo", "Lote 2")


@pytest.mark.parametrize(
    ("cell", "expected_type", "expected_name"),
    [
        ("Plátano", "frutales", "Plátano"),
        ("platano", "frutales", "Plátano"),
        ("Cacao", "bebidas", "Cacao"),
        ("MAIZ", "cereales", "Maíz"),
        ("Café", "bebidas", "Café"),
    ],
)
@pytest.mark.no_default_costs
def test_import_maps_the_old_labels_and_fills_the_name(
    tenant_admin, cell, expected_type, expected_name
):
    tenant, admin = tenant_admin
    row = {
        **_payload(type=cell),
        "location": "Lote 1",
        "planting_cost": "0",
        "maintenance_cost": "0",
    }

    response = _client(admin).post(IMPORT_URL, {"records": [row]}, format="json")

    assert response.status_code == 201, response.data
    crop = Crop.objects.get(tenant=tenant)
    assert (crop.type, crop.name) == (expected_type, expected_name)


def test_import_keeps_the_file_name_over_the_alias(tenant_admin):
    tenant, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL, {"records": [_payload(type="Plátano", name="Dominico hartón")]}, format="json"
    )

    assert response.status_code == 201, response.data
    crop = Crop.objects.get(tenant=tenant)
    assert (crop.type, crop.name) == ("frutales", "Dominico hartón")


@pytest.mark.no_default_costs
def test_import_reports_missing_name_and_location_with_their_labels(tenant_admin):
    _, admin = tenant_admin
    row = {**_payload(type="cereales"), "planting_cost": "0", "maintenance_cost": "0"}

    response = _client(admin).post(IMPORT_URL, {"records": [row]}, format="json")

    assert response.status_code == 400
    fields = response.data["errors"][0]["fields"]
    assert fields["name"] == ["Campo 'Nombre' es requerido"]
    assert fields["location"] == ["Campo 'Ubicación' es requerido"]


def test_import_rejects_an_unknown_type_with_the_category_labels(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).post(
        IMPORT_URL, {"records": [_payload(type="Quinoa")]}, format="json"
    )

    assert response.status_code == 400
    message = response.data["errors"][0]["fields"]["type"][0]
    assert message.startswith("'Quinoa' no es válido para 'Tipo'")
    assert "Raíces y tubérculos" in message


# ── A deleted crop frees its code ─────────────────────────────────────────────


def test_create_reuses_the_code_of_a_soft_deleted_crop(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001").soft_delete()

    response = _client(admin).post(CROPS_URL, _payload("CUL-001"), format="json")

    assert response.status_code == 201
    assert Crop.objects.filter(tenant=tenant, code="CUL-001", deleted_at__isnull=True).count() == 1


def test_import_reuses_the_code_of_a_soft_deleted_crop(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001").soft_delete()

    response = _client(admin).post(IMPORT_URL, {"records": [_payload("CUL-001")]}, format="json")

    assert response.status_code == 201
    assert response.data["created"] == 1


def test_two_live_crops_still_cannot_share_a_code(tenant_admin):
    tenant, admin = tenant_admin
    _make_crop(tenant, "CUL-001").soft_delete()
    _make_crop(tenant, "CUL-001")

    response = _client(admin).post(CROPS_URL, _payload("CUL-001"), format="json")

    assert response.status_code == 400
    assert "code" in response.data["errors"]
