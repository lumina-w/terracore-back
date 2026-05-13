"""Tests del endpoint POST /api/v1/sync/ — offline-first sync."""

import uuid
from datetime import date, datetime, timedelta, timezone as dt_timezone

import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch
from rest_framework.test import APIClient


SYNC_URL = "/api/v1/sync/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _admin(tenant, email="admin@a.com"):
    return User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


def _operator(tenant, email="op@a.com"):
    return User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )


def _utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=dt_timezone.utc)
    return dt.isoformat()


def _animal_payload(code="A1", name="Vaca 1"):
    return {"code": code, "name": name, "type": "bovino", "health_status": "sano"}


@pytest.mark.django_db
class TestSyncEmpty:
    def test_empty_changes_and_no_data_returns_empty(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        resp = _client(user).post(
            SYNC_URL,
            {"last_sync_at": _utc(datetime.now(dt_timezone.utc) + timedelta(days=1)),
             "changes": []},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert resp.data["server_changes"] == []
        assert resp.data["conflicts"] == []
        assert resp.data["applied"] == []


@pytest.mark.django_db
class TestSyncInsert:
    def test_insert_creates_row_with_tenant(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        obj_id = uuid.uuid4()
        resp = _client(user).post(
            SYNC_URL,
            {
                "changes": [{
                    "table": "animals",
                    "operation": "INSERT",
                    "id": str(obj_id),
                    "payload": _animal_payload(),
                    "client_updated_at": _utc(datetime.now(dt_timezone.utc)),
                }]
            },
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert resp.data["conflicts"] == []
        assert len(resp.data["applied"]) == 1
        a = Animal.objects.get(pk=obj_id)
        assert a.tenant_id == ta.id
        assert a.version == 1
        assert a.deleted_at is None


@pytest.mark.django_db
class TestSyncUpdate:
    def test_client_wins_when_client_timestamp_is_newer(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        a = Animal.objects.create(tenant=ta, code="A1", name="Old", type="bovino")
        server_ts = a.updated_at
        client_ts = server_ts + timedelta(seconds=10)
        resp = _client(user).post(
            SYNC_URL,
            {
                "changes": [{
                    "table": "animals",
                    "operation": "UPDATE",
                    "id": str(a.id),
                    "payload": {"name": "New"},
                    "client_updated_at": _utc(client_ts),
                }]
            },
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert resp.data["conflicts"] == []
        a.refresh_from_db()
        assert a.name == "New"
        assert a.version == 2

    def test_server_wins_when_client_timestamp_is_older(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        a = Animal.objects.create(tenant=ta, code="A1", name="Server", type="bovino")
        client_ts = a.updated_at - timedelta(hours=1)
        resp = _client(user).post(
            SYNC_URL,
            {
                "changes": [{
                    "table": "animals",
                    "operation": "UPDATE",
                    "id": str(a.id),
                    "payload": {"name": "Stale"},
                    "client_updated_at": _utc(client_ts),
                }]
            },
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert len(resp.data["conflicts"]) == 1
        assert resp.data["conflicts"][0]["reason"] == "server_wins_timestamp"
        a.refresh_from_db()
        assert a.name == "Server"


@pytest.mark.django_db
class TestSyncDelete:
    def test_soft_delete_sets_deleted_at_and_bumps_version(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        a = Animal.objects.create(tenant=ta, code="A1", name="X", type="bovino")
        resp = _client(user).post(
            SYNC_URL,
            {
                "changes": [{
                    "table": "animals",
                    "operation": "DELETE",
                    "id": str(a.id),
                    "payload": {},
                    "client_updated_at": _utc(datetime.now(dt_timezone.utc)),
                }]
            },
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert resp.data["conflicts"] == []
        a.refresh_from_db()
        assert a.deleted_at is not None
        assert a.version == 2
        assert _client(user).get(f"/api/v1/animals/{a.id}/").status_code == 404

    def test_delete_by_operator_is_rejected(self, two_tenants):
        ta, _ = two_tenants
        op = _operator(ta)
        a = Animal.objects.create(tenant=ta, code="A1", name="X", type="bovino")
        resp = _client(op).post(
            SYNC_URL,
            {
                "changes": [{
                    "table": "animals",
                    "operation": "DELETE",
                    "id": str(a.id),
                    "payload": {},
                    "client_updated_at": _utc(datetime.now(dt_timezone.utc)),
                }]
            },
            format="json",
        )
        assert resp.status_code == 200
        assert len(resp.data["conflicts"]) == 1
        assert resp.data["conflicts"][0]["reason"] == "forbidden_role"
        a.refresh_from_db()
        assert a.deleted_at is None


@pytest.mark.django_db
class TestSyncCrossTenant:
    def test_cross_tenant_update_returns_403_and_aborts(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua@a.com")
        animal_b = Animal.objects.create(tenant=tb, code="B1", name="Other", type="bovino")
        resp = _client(ua).post(
            SYNC_URL,
            {
                "changes": [{
                    "table": "animals",
                    "operation": "UPDATE",
                    "id": str(animal_b.id),
                    "payload": {"name": "Hacked"},
                    "client_updated_at": _utc(datetime.now(dt_timezone.utc) + timedelta(hours=1)),
                }]
            },
            format="json",
        )
        assert resp.status_code == 403
        animal_b.refresh_from_db()
        assert animal_b.name == "Other"


@pytest.mark.django_db
class TestSyncPull:
    def test_pull_returns_only_after_last_sync_at(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        Animal.objects.create(tenant=ta, code="A1", name="N1", type="bovino")
        Animal.objects.create(tenant=ta, code="A2", name="N2", type="bovino")
        cutoff = datetime.now(dt_timezone.utc)
        # Crear dos animales más después del corte
        a3 = Animal.objects.create(tenant=ta, code="A3", name="N3", type="bovino")
        a4 = Animal.objects.create(tenant=ta, code="A4", name="N4", type="bovino")

        resp = _client(user).post(
            SYNC_URL, {"last_sync_at": _utc(cutoff)}, format="json"
        )
        assert resp.status_code == 200
        ids = {c["id"] for c in resp.data["server_changes"]}
        assert str(a3.id) in ids and str(a4.id) in ids
        assert len(resp.data["server_changes"]) == 2

    def test_pull_includes_soft_deleted_as_delete_op(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        cutoff = datetime.now(dt_timezone.utc) - timedelta(seconds=1)
        a = Animal.objects.create(tenant=ta, code="A1", name="X", type="bovino")
        # soft-delete vía sync
        _client(user).post(
            SYNC_URL,
            {"changes": [{
                "table": "animals", "operation": "DELETE", "id": str(a.id),
                "payload": {}, "client_updated_at": _utc(datetime.now(dt_timezone.utc)),
            }]},
            format="json",
        )
        resp = _client(user).post(
            SYNC_URL, {"last_sync_at": _utc(cutoff)}, format="json"
        )
        assert resp.status_code == 200
        rows = [c for c in resp.data["server_changes"] if c["id"] == str(a.id)]
        assert len(rows) == 1
        assert rows[0]["operation"] == "DELETE"

    def test_pull_only_returns_own_tenant(self, two_tenants):
        ta, tb = two_tenants
        ua = _admin(ta, "ua@a.com")
        Animal.objects.create(tenant=ta, code="A1", name="Mine", type="bovino")
        Animal.objects.create(tenant=tb, code="B1", name="Other", type="bovino")
        resp = _client(ua).post(SYNC_URL, {}, format="json")
        assert resp.status_code == 200
        names = [c["payload"]["name"] for c in resp.data["server_changes"]
                 if c["table"] == "animals"]
        assert names == ["Mine"]


@pytest.mark.django_db
class TestSyncVersionAtomicity:
    def test_two_consecutive_updates_increment_version(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        a = Animal.objects.create(tenant=ta, code="A1", name="V1", type="bovino")
        assert a.version == 1

        # Primer update
        _client(user).post(
            SYNC_URL,
            {"changes": [{
                "table": "animals", "operation": "UPDATE", "id": str(a.id),
                "payload": {"name": "V2"},
                "client_updated_at": _utc(datetime.now(dt_timezone.utc) + timedelta(seconds=10)),
            }]},
            format="json",
        )
        a.refresh_from_db()
        assert a.version == 2

        # Segundo update
        _client(user).post(
            SYNC_URL,
            {"changes": [{
                "table": "animals", "operation": "UPDATE", "id": str(a.id),
                "payload": {"name": "V3"},
                "client_updated_at": _utc(datetime.now(dt_timezone.utc) + timedelta(seconds=20)),
            }]},
            format="json",
        )
        a.refresh_from_db()
        assert a.version == 3


@pytest.mark.django_db
class TestSyncUnauth:
    def test_unauthenticated_returns_401(self):
        resp = APIClient().post(SYNC_URL, {}, format="json")
        assert resp.status_code == 401


@pytest.mark.django_db
class TestSyncOtherTables:
    """Smoke tests para las otras tablas registradas."""

    def test_supply_insert_via_sync(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        obj_id = uuid.uuid4()
        resp = _client(user).post(
            SYNC_URL,
            {"changes": [{
                "table": "supplies", "operation": "INSERT", "id": str(obj_id),
                "payload": {"name": "Maíz", "category": "alimento",
                            "quantity": "10", "min_quantity": "5", "unit": "kg"},
                "client_updated_at": _utc(datetime.now(dt_timezone.utc)),
            }]},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert Supply.objects.filter(pk=obj_id, tenant=ta).exists()

    def test_tool_insert_via_sync(self, two_tenants):
        ta, _ = two_tenants
        user = _admin(ta)
        obj_id = uuid.uuid4()
        resp = _client(user).post(
            SYNC_URL,
            {"changes": [{
                "table": "tools", "operation": "INSERT", "id": str(obj_id),
                "payload": {"name": "Pala", "condition": "bueno"},
                "client_updated_at": _utc(datetime.now(dt_timezone.utc)),
            }]},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        assert Tool.objects.filter(pk=obj_id, tenant=ta).exists()
