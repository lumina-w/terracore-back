"""Actividad reciente e historial: se registra todo cambio, también el propio.

Antes `notify_admins` excluía al autor, así que quien trabajaba solo (o era el
único admin) no veía nada de lo que hacía; los módulos nuevos (cultivos, sedes,
usuarios, finanzas...) no tenían señales; el borrado suave salía como
"actualizó" y las importaciones CSV no dejaban rastro.
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from django.core import mail
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from crops.models import Crop
from facilities.models import Facility, UserFacilityPermission
from finance.models import Supplier
from notifications.models import Notification

T = Notification.Type
LIST_URL = "/api/v1/notifications/"
LOG_CSV_URL = "/api/v1/notifications/log-csv/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def solo(db):
    """Un tenant enterprise con un único usuario: el admin."""
    tenant = Tenant.objects.create(name="Finca Solitaria", plan="enterprise")
    admin = User.objects.create_user(
        email="solo@finca.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        full_name="Ana Admin",
    )
    return tenant, admin


def _types(tenant, user):
    return list(
        Notification.objects.filter(tenant=tenant, recipient=user)
        .order_by("created_at")
        .values_list("type", flat=True)
    )


def _animal(code="A1", **extra):
    return {
        "code": code,
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-03-10",
        "weight_kg": "450.00",
        "health_status": "sano",
        "location": "Establo",
        "purchase_price": "1500000.00",
        **extra,
    }


def _crop(code="C1", **extra):
    return {
        "code": code,
        "type": "bebidas",
        "variety": "CCN-51",
        "area_hectares": "1.50",
        "planting_date": "2025-01-15",
        "status": "activo",
        **extra,
    }


@pytest.mark.django_db
class TestActorSeesOwnChanges:
    def test_lone_admin_gets_own_entry_unread(self, solo):
        tenant, admin = solo
        resp = _client(admin).post("/api/v1/animals/", _animal(), format="json")
        assert resp.status_code == 201
        n = Notification.objects.get(tenant=tenant, recipient=admin)
        assert n.type == T.ANIMAL_CREATED
        assert n.actor == admin
        assert n.read is False
        assert n.event_id is not None

    def test_other_admin_gets_unread_copy_sharing_the_event(self, solo):
        tenant, admin = solo
        other = User.objects.create_user(
            email="otro@finca.com", password="x1234567", tenant=tenant, role=User.Role.ADMIN
        )
        _client(admin).post("/api/v1/animals/", _animal(), format="json")
        mine = Notification.objects.get(recipient=admin)
        theirs = Notification.objects.get(recipient=other)
        assert mine.event_id == theirs.event_id
        assert theirs.read is False
        # El feed global muestra el evento una sola vez.
        resp = _client(other).get(LIST_URL + "?global=true")
        assert resp.data["count"] == 1

    def test_soft_delete_is_recorded_as_a_delete(self, solo):
        tenant, admin = solo
        client = _client(admin)
        animal_id = client.post("/api/v1/animals/", _animal(), format="json").data["id"]
        assert client.delete(f"/api/v1/animals/{animal_id}/").status_code == 204
        assert _types(tenant, admin) == [T.ANIMAL_CREATED, T.ANIMAL_DELETED]

    def test_update_records_changes(self, solo):
        tenant, admin = solo
        client = _client(admin)
        animal_id = client.post("/api/v1/animals/", _animal(), format="json").data["id"]
        client.patch(f"/api/v1/animals/{animal_id}/", {"weight_kg": "480.00"}, format="json")
        n = Notification.objects.filter(recipient=admin, type=T.ANIMAL_UPDATED).get()
        assert "peso_kg" in n.metadata["cambios"]


@pytest.mark.django_db
class TestEveryModuleIsRecorded:
    def test_crops_create_update_delete(self, solo):
        tenant, admin = solo
        client = _client(admin)
        crop_id = client.post("/api/v1/crops/", _crop(), format="json").data["id"]
        client.patch(
            f"/api/v1/crops/{crop_id}/",
            {"close_reason": "cosecha_final", "closed_at": date.today().isoformat()},
            format="json",
        )
        client.delete(f"/api/v1/crops/{crop_id}/")
        assert _types(tenant, admin) == [T.CROP_CREATED, T.CROP_UPDATED, T.CROP_DELETED]

    def test_facility_and_access(self, solo):
        tenant, admin = solo
        client = _client(admin)
        fac_id = client.post("/api/v1/facilities/", {"name": "Finca Norte"}, format="json").data[
            "id"
        ]
        op = User.objects.create_user(
            email="op@finca.com", password="x1234567", tenant=tenant, role=User.Role.OPERATOR
        )
        perm = client.post(
            "/api/v1/facilities/permissions/",
            {"user": str(op.pk), "facility": fac_id},
            format="json",
        )
        assert perm.status_code == 201
        client.delete(f"/api/v1/facilities/permissions/{perm.data['id']}/")
        client.delete(f"/api/v1/facilities/{fac_id}/")
        types = _types(tenant, admin)
        assert T.FACILITY_CREATED in types
        assert T.FACILITY_ACCESS_GRANTED in types
        assert T.FACILITY_ACCESS_REVOKED in types
        assert T.FACILITY_DELETED in types

    def test_supplier_and_user(self, solo):
        tenant, admin = solo
        client = _client(admin)
        client.post("/api/v1/finance/suppliers/", {"name": "Agro S.A."}, format="json")
        client.post(
            "/api/v1/auth/users/",
            {"full_name": "Nuevo", "email": "nuevo@finca.com", "role": "operator"},
            format="json",
        )
        types = _types(tenant, admin)
        assert T.SUPPLIER_CREATED in types
        assert T.USER_CREATED in types

    def test_plan_and_operation_type_changes(self, solo):
        tenant, admin = solo
        resp = _client(admin).patch(
            "/api/v1/billing/status/", {"operation_type": "agricola"}, format="json"
        )
        assert resp.status_code == 200
        assert T.OPERATION_TYPE_CHANGED in _types(tenant, admin)

    def test_no_actor_means_no_entry(self, solo):
        tenant, _ = solo
        Supplier.objects.create(tenant=tenant, name="Sin usuario")
        assert Notification.objects.filter(tenant=tenant).count() == 0

    def test_login_does_not_log_a_user_update(self, solo):
        tenant, admin = solo
        resp = APIClient().post(
            "/api/v1/auth/login/", {"email": admin.email, "password": "pass1234"}, format="json"
        )
        assert resp.status_code == 200
        assert Notification.objects.filter(tenant=tenant).count() == 0


@pytest.mark.django_db
class TestCsvImports:
    def test_animal_import_leaves_one_summary_entry(self, solo):
        tenant, admin = solo
        records = [_animal(f"IMP{i}") for i in range(5)]
        resp = _client(admin).post("/api/v1/animals/import/", {"records": records}, format="json")
        assert resp.status_code == 201
        assert resp.data["activity_logged"] is True
        notes = Notification.objects.filter(tenant=tenant, recipient=admin)
        assert notes.count() == 1
        n = notes.get()
        assert n.type == T.CSV_IMPORT_REQUEST
        assert n.metadata["module"] == "animales"
        assert n.metadata["created"] == 5
        assert n.metadata["updated"] == 0
        assert n.metadata["row_count"] == 5

    def test_crop_import_leaves_one_summary_entry(self, solo):
        tenant, admin = solo
        records = [_crop(f"CI{i}") for i in range(3)]
        resp = _client(admin).post("/api/v1/crops/import/", {"records": records}, format="json")
        assert resp.status_code == 201
        n = Notification.objects.get(tenant=tenant, recipient=admin)
        assert n.metadata["module"] == "cultivos"
        assert n.metadata["created"] == 3
        assert Crop.objects.filter(tenant=tenant).count() == 3

    def test_failed_import_leaves_nothing(self, solo):
        tenant, admin = solo
        records = [_animal("OK1"), _animal("BAD", weight_kg="mucho")]
        resp = _client(admin).post("/api/v1/animals/import/", {"records": records}, format="json")
        assert resp.status_code == 400
        assert Notification.objects.filter(tenant=tenant).count() == 0

    def test_client_log_csv_after_server_import_is_not_duplicated(self, solo):
        tenant, admin = solo
        client = _client(admin)
        client.post("/api/v1/animals/import/", {"records": [_animal("D1")]}, format="json")
        resp = client.post(
            LOG_CSV_URL,
            {"action": "importacion", "module": "animales", "row_count": 1},
            format="json",
        )
        assert resp.status_code == 200
        assert Notification.objects.filter(tenant=tenant, type=T.CSV_IMPORT_REQUEST).count() == 1

    def test_log_csv_records_actor_and_created_updated(self, solo):
        tenant, admin = solo
        resp = _client(admin).post(
            LOG_CSV_URL,
            {"action": "importacion", "module": "insumos", "created": 4, "updated": 2},
            format="json",
        )
        assert resp.status_code == 201
        n = Notification.objects.get(tenant=tenant, recipient=admin)
        assert n.metadata["row_count"] == 6
        assert n.metadata["created"] == 4
        assert "4 creados" in n.message and "2 actualizados" in n.message


@pytest.mark.django_db
class TestSyncActivity:
    def _push(self, admin, animals):
        return _client(admin).post("/api/v1/sync/", {"animals": animals}, format="json")

    def _record(self, code):
        return {
            "id": str(uuid.uuid4()),
            "version": 1,
            **{k: v for k, v in _animal(code).items()},
        }

    def test_single_change_is_recorded_normally(self, solo):
        tenant, admin = solo
        resp = self._push(admin, [self._record("S1")])
        assert resp.status_code == 200
        assert _types(tenant, admin) == [T.ANIMAL_CREATED]

    def test_many_changes_are_grouped_into_one_entry(self, solo):
        tenant, admin = solo
        resp = self._push(admin, [self._record(f"S{i}") for i in range(4)])
        assert len(resp.json()["accepted"]) == 4
        n = Notification.objects.get(tenant=tenant, recipient=admin)
        assert n.type == T.ANIMAL_CREATED
        assert n.metadata["cantidad"] == 4
        assert "4 animales" in n.message

    def test_rejected_record_leaves_no_entry(self, solo):
        tenant, admin = solo
        Animal.objects.create(
            tenant=tenant,
            code="DUP",
            name="x",
            type="bovino",
            breed="h",
            birth_date=date(2020, 1, 1),
            weight_kg=Decimal("1"),
            location="l",
            purchase_price=Decimal("1"),
        )
        Notification.objects.all().delete()
        resp = self._push(admin, [self._record("DUP")])
        assert resp.json()["rejected"]
        assert Notification.objects.filter(tenant=tenant).count() == 0


@pytest.mark.django_db
def test_facility_permission_row_for_admin_is_refused(solo):
    tenant, admin = solo
    fac = Facility.objects.create(tenant=tenant, name="F")
    resp = _client(admin).post(
        "/api/v1/facilities/permissions/",
        {"user": str(admin.pk), "facility": str(fac.pk)},
        format="json",
    )
    assert resp.status_code == 400
    assert not UserFacilityPermission.objects.exists()
    assert mail.outbox == []
