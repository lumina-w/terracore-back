"""Crop CRUD, tenant isolation, role permissions, filters and CSV import."""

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
        "type": "platano",
        "variety": "Hartón",
        "area_hectares": "2.50",
        "planting_date": "2025-01-15",
        "status": "activo",
    }
    payload.update(overrides)
    return payload


def _make_crop(tenant, code, **kwargs):
    defaults = {
        "type": "cacao",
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


def test_update_to_the_code_of_a_soft_deleted_crop_is_a_400(tenant_admin):
    tenant, admin = tenant_admin
    deleted = _make_crop(tenant, "CUL-001")
    deleted.soft_delete()
    crop = _make_crop(tenant, "CUL-002")

    response = _client(admin).patch(f"{CROPS_URL}{crop.id}/", {"code": "CUL-001"}, format="json")

    assert response.status_code == 400
    assert "code" in response.data["errors"]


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
    _make_crop(tenant, "CUL-001", type="platano", status="activo")
    _make_crop(tenant, "CUL-002", type="cacao", status="cosechado")

    by_type = _client(admin).get(CROPS_URL, {"type": "platano"})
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
    _make_crop(tenant, "CUL-002", type="cacao")

    assert created.status_code == 201
    assert created.data["type"] == "hortalizas"
    by_type = client.get(CROPS_URL, {"type": "hortalizas"})
    assert [c["code"] for c in by_type.data] == ["HOR-001"]


def test_unknown_crop_type_is_still_rejected(tenant_admin):
    _, admin = tenant_admin

    response = _client(admin).post(CROPS_URL, _payload(type="frutales"), format="json")

    assert response.status_code == 400
