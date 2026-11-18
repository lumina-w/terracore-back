"""Facility CRUD endpoint: tenant filtering, admin write gating, per-plan limit."""

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission

FACILITIES_URL = "/api/v1/facilities/"
PERMISSIONS_URL = "/api/v1/facilities/permissions/"
SYNC_URL = "/api/v1/sync/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _user(plan, role=User.Role.ADMIN, tenant=None, trial=False):
    # El plan vive solo en `Tenant.plan`. Un trial no es un plan: es un tenant
    # con `trial_ends_at` en el futuro, y se gatea por el plan que está probando.
    tenant = tenant or Tenant.objects.create(
        name=f"Farm-{plan}",
        plan=plan,
        trial_ends_at=timezone.now() + timedelta(days=14) if trial else None,
    )
    user = User.objects.create_user(
        email=f"{plan}-{role}-{tenant.id}@test.com",
        password="pass1234",
        tenant=tenant,
        role=role,
    )
    return tenant, user


def _rows(data):
    return data["results"] if isinstance(data, dict) else data


def _facility_body(name):
    return {"name": name, "type": "farm", "address": "Vereda Central", "is_active": True}


@pytest.mark.django_db
class TestFacilityEndpoint:
    # Checks a field the test client would otherwise fill in.
    @pytest.mark.no_default_costs
    def test_address_is_required(self):
        _, user = _user(Tenant.Plan.PROFESIONAL)
        resp = _api(user).post(FACILITIES_URL, {"name": "Finca 1"}, format="json")
        assert resp.status_code == 400
        assert "address" in resp.data["errors"]

    def test_admin_creates_facility(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        resp = _api(user).post(FACILITIES_URL, _facility_body("Finca 1"), format="json")
        assert resp.status_code == 201
        assert Facility.objects.for_tenant(tenant).count() == 1

    def test_readonly_can_read(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL, role=User.Role.READONLY)
        Facility.objects.create(tenant=tenant, name="Finca 1")
        resp = _api(user).get(FACILITIES_URL)
        assert resp.status_code == 200
        assert len(_rows(resp.data)) == 1

    def test_readonly_cannot_write(self):
        _, user = _user(Tenant.Plan.PROFESIONAL, role=User.Role.READONLY)
        resp = _api(user).post(FACILITIES_URL, {"name": "X"}, format="json")
        assert resp.status_code == 403

    def test_operator_cannot_write(self):
        _, user = _user(Tenant.Plan.PROFESIONAL, role=User.Role.OPERATOR)
        resp = _api(user).post(FACILITIES_URL, {"name": "X"}, format="json")
        assert resp.status_code == 403

    def test_tenant_isolation(self):
        tenant_a, user_a = _user(Tenant.Plan.PROFESIONAL)
        tenant_b = Tenant.objects.create(name="Other")
        Facility.objects.create(tenant=tenant_b, name="Ajena")
        resp = _api(user_a).get(FACILITIES_URL)
        assert _rows(resp.data) == []

    def test_duplicate_name_returns_400(self):
        _, user = _user(Tenant.Plan.PROFESIONAL)
        _api(user).post(FACILITIES_URL, _facility_body("Dup"), format="json")
        resp = _api(user).post(FACILITIES_URL, _facility_body("Dup"), format="json")
        assert resp.status_code == 400
        assert resp.data["errors"]["name"] == [
            "Ya existe una sede con este nombre. Usa otro nombre."
        ]

    # ── Nombre repetido al editar (antes: IntegrityError y 500) ──────
    def test_patch_duplicate_name_returns_400(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Facility.objects.create(tenant=tenant, name="Norte")
        sur = Facility.objects.create(tenant=tenant, name="Sur")
        resp = _api(user).patch(f"{FACILITIES_URL}{sur.id}/", {"name": "Norte"}, format="json")
        assert resp.status_code == 400
        assert isinstance(resp.data["detail"], str)
        assert resp.data["errors"]["name"] == [
            "Ya existe una sede con este nombre. Usa otro nombre."
        ]
        sur.refresh_from_db()
        assert sur.name == "Sur"

    def test_put_duplicate_name_returns_400(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Facility.objects.create(tenant=tenant, name="Norte")
        sur = Facility.objects.create(tenant=tenant, name="Sur")
        resp = _api(user).put(
            f"{FACILITIES_URL}{sur.id}/",
            {"name": "Norte", "type": "farm", "address": "Vereda Central", "is_active": True},
            format="json",
        )
        assert resp.status_code == 400
        assert "name" in resp.data["errors"]

    def test_patch_to_soft_deleted_name_is_allowed(self):
        # El nombre de una sede borrada (que el listado ya no muestra) queda libre.
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Facility.objects.create(tenant=tenant, name="Vieja").soft_delete()
        actual = Facility.objects.create(tenant=tenant, name="Actual")
        resp = _api(user).patch(f"{FACILITIES_URL}{actual.id}/", {"name": "Vieja"}, format="json")
        assert resp.status_code == 200
        actual.refresh_from_db()
        assert actual.name == "Vieja"

    def test_create_with_soft_deleted_name_is_allowed(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        old = Facility.objects.create(tenant=tenant, name="Vieja")
        old.soft_delete()
        resp = _api(user).post(FACILITIES_URL, _facility_body("Vieja"), format="json")
        assert resp.status_code == 201
        assert resp.data["id"] != str(old.id)
        # La borrada sigue en la tabla, fuera del listado.
        assert Facility.objects.filter(tenant=tenant, name="Vieja").count() == 2
        listed = _rows(_api(user).get(FACILITIES_URL).data)
        assert [row["id"] for row in listed] == [resp.data["id"]]

    def test_delete_then_recreate_through_the_api(self):
        _, user = _user(Tenant.Plan.PROFESIONAL)
        api = _api(user)
        first = api.post(FACILITIES_URL, _facility_body("Finca 1"), format="json")
        assert first.status_code == 201
        assert api.delete(f"{FACILITIES_URL}{first.data['id']}/").status_code == 204
        again = api.post(FACILITIES_URL, _facility_body("Finca 1"), format="json")
        assert again.status_code == 201

    def test_recreated_name_is_still_taken_among_live_facilities(self):
        # El contrato del duplicado activo no cambia: mismo 400 y mismo mensaje.
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Facility.objects.create(tenant=tenant, name="Vieja").soft_delete()
        Facility.objects.create(tenant=tenant, name="Vieja")
        resp = _api(user).post(FACILITIES_URL, _facility_body("Vieja"), format="json")
        assert resp.status_code == 400
        assert resp.data["errors"]["name"] == [
            "Ya existe una sede con este nombre. Usa otro nombre."
        ]

    def test_same_name_in_another_tenant_can_be_created(self):
        tenant_a, _ = _user(Tenant.Plan.PROFESIONAL)
        _tenant_b, user_b = _user(Tenant.Plan.PROFESIONAL)
        Facility.objects.create(tenant=tenant_a, name="Norte")
        resp = _api(user_b).post(FACILITIES_URL, _facility_body("Norte"), format="json")
        assert resp.status_code == 201

    def test_patch_keeping_own_name_is_ok(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        f = Facility.objects.create(tenant=tenant, name="Norte")
        resp = _api(user).patch(
            f"{FACILITIES_URL}{f.id}/", {"name": "Norte", "address": "Km 3"}, format="json"
        )
        assert resp.status_code == 200
        f.refresh_from_db()
        assert f.address == "Km 3"

    def test_duplicate_name_leaves_the_connection_usable(self):
        # En PostgreSQL un IntegrityError sin savepoint aborta la transacción y
        # cualquier consulta posterior falla. Aquí la siguiente edición tiene
        # que funcionar.
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        Facility.objects.create(tenant=tenant, name="Norte")
        sur = Facility.objects.create(tenant=tenant, name="Sur")
        client = _api(user)
        assert (
            client.patch(f"{FACILITIES_URL}{sur.id}/", {"name": "Norte"}, format="json").status_code
            == 400
        )
        resp = client.patch(f"{FACILITIES_URL}{sur.id}/", {"name": "Sur 2"}, format="json")
        assert resp.status_code == 200
        assert Facility.objects.get(pk=sur.pk).name == "Sur 2"

    def test_soft_delete(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        f = Facility.objects.create(tenant=tenant, name="ToDelete")
        resp = _api(user).delete(f"{FACILITIES_URL}{f.id}/")
        assert resp.status_code == 204
        f.refresh_from_db()
        assert f.deleted_at is not None
        assert _rows(_api(user).get(FACILITIES_URL).data) == []

    # ── Tope por plan ────────────────────────────────────────────────
    def test_semilla_limit_one(self):
        tenant, user = _user(Tenant.Plan.SEMILLA)
        assert (
            _api(user).post(FACILITIES_URL, _facility_body("F1"), format="json").status_code == 201
        )
        resp = _api(user).post(FACILITIES_URL, _facility_body("F2"), format="json")
        assert resp.status_code == 400
        assert resp.data["limit"] == 1
        assert resp.data["current_count"] == 1
        assert resp.data["plan"] == "SEMILLA"
        assert Facility.objects.for_tenant(tenant).count() == 1

    def test_inactive_facility_counts_against_limit(self):
        # El front cuenta igual: una sede inactiva sigue ocupando cupo; solo
        # la borrada (soft-delete) lo libera.
        tenant, user = _user(Tenant.Plan.SEMILLA)
        Facility.objects.create(tenant=tenant, name="F1", is_active=False)
        resp = _api(user).post(FACILITIES_URL, _facility_body("F2"), format="json")
        assert resp.status_code == 400
        assert resp.data["current_count"] == 1

    def test_semilla_trial_limit_one(self):
        tenant, user = _user(Tenant.Plan.SEMILLA, trial=True)
        _api(user).post(FACILITIES_URL, _facility_body("F1"), format="json")
        resp = _api(user).post(FACILITIES_URL, _facility_body("F2"), format="json")
        assert resp.status_code == 400
        assert resp.data["limit"] == 1

    def test_profesional_limit_five(self):
        tenant, user = _user(Tenant.Plan.PROFESIONAL)
        for i in range(5):
            assert (
                _api(user).post(FACILITIES_URL, _facility_body(f"F{i}"), format="json").status_code
                == 201
            )
        resp = _api(user).post(FACILITIES_URL, _facility_body("F6"), format="json")
        assert resp.status_code == 400
        assert resp.data["limit"] == 5
        assert resp.data["plan"] == "PROFESIONAL"
        assert Facility.objects.for_tenant(tenant).count() == 5

    def test_enterprise_no_limit(self):
        tenant, user = _user(Tenant.Plan.ENTERPRISE)
        for i in range(7):
            assert (
                _api(user).post(FACILITIES_URL, _facility_body(f"F{i}"), format="json").status_code
                == 201
            )
        assert Facility.objects.for_tenant(tenant).count() == 7

    def test_soft_deleted_does_not_count_against_limit(self):
        tenant, user = _user(Tenant.Plan.SEMILLA)
        f = Facility.objects.create(tenant=tenant, name="F1")
        f.soft_delete()
        resp = _api(user).post(FACILITIES_URL, _facility_body("F2"), format="json")
        assert resp.status_code == 201

    # ── /sync/ no es una puerta trasera para el tope ─────────────────
    def test_sync_push_cannot_create_facilities(self):
        # Facility no está en `_MODELS` de sync: la clave `facilities` se
        # ignora, así que un Semilla en su tope no puede colar una segunda sede.
        tenant, user = _user(Tenant.Plan.SEMILLA)
        Facility.objects.create(tenant=tenant, name="F1")
        body = {
            "facilities": [
                {
                    "id": str(uuid.uuid4()),
                    "name": "Colada",
                    "type": "farm",
                    "is_active": True,
                    "version": 1,
                }
            ]
        }
        resp = _api(user).post(SYNC_URL, body, format="json")
        assert resp.status_code == 200
        assert resp.data["accepted"] == []
        assert list(Facility.objects.for_tenant(tenant).values_list("name", flat=True)) == ["F1"]


def _member(tenant, role=User.Role.OPERATOR, email=None):
    return User.objects.create_user(
        email=email or f"m-{role}-{tenant.id}@test.com",
        password="pass1234",
        tenant=tenant,
        role=role,
    )


@pytest.mark.django_db
class TestUserFacilityPermissionEndpoint:
    def _ctx(self):
        tenant, admin = _user(Tenant.Plan.PROFESIONAL)
        facility = Facility.objects.create(tenant=tenant, name="Finca 1")
        member = _member(tenant)
        return tenant, admin, facility, member

    def test_admin_assigns_access(self):
        tenant, admin, facility, member = self._ctx()
        resp = _api(admin).post(
            PERMISSIONS_URL,
            {"user": str(member.id), "facility": str(facility.id)},
            format="json",
        )
        assert resp.status_code == 201
        assert UserFacilityPermission.objects.filter(user=member, facility=facility).exists()

    def test_list_returns_tenant_permissions(self):
        tenant, admin, facility, member = self._ctx()
        UserFacilityPermission.objects.create(tenant=tenant, user=member, facility=facility)
        resp = _api(admin).get(PERMISSIONS_URL)
        assert resp.status_code == 200
        assert len(_rows(resp.data)) == 1

    def test_delete_revokes_access(self):
        tenant, admin, facility, member = self._ctx()
        perm = UserFacilityPermission.objects.create(tenant=tenant, user=member, facility=facility)
        resp = _api(admin).delete(f"{PERMISSIONS_URL}{perm.id}/")
        assert resp.status_code == 204
        assert not UserFacilityPermission.objects.filter(id=perm.id).exists()

    def test_duplicate_assignment_returns_400(self):
        tenant, admin, facility, member = self._ctx()
        UserFacilityPermission.objects.create(tenant=tenant, user=member, facility=facility)
        resp = _api(admin).post(
            PERMISSIONS_URL,
            {"user": str(member.id), "facility": str(facility.id)},
            format="json",
        )
        assert resp.status_code == 400

    def test_non_admin_forbidden(self):
        tenant, admin, facility, member = self._ctx()
        assert _api(member).get(PERMISSIONS_URL).status_code == 403
        resp = _api(member).post(
            PERMISSIONS_URL,
            {"user": str(member.id), "facility": str(facility.id)},
            format="json",
        )
        assert resp.status_code == 403

    def test_cannot_assign_cross_tenant_facility(self):
        tenant, admin, facility, member = self._ctx()
        other_tenant = Tenant.objects.create(name="Other")
        other_facility = Facility.objects.create(tenant=other_tenant, name="Ajena")
        resp = _api(admin).post(
            PERMISSIONS_URL,
            {"user": str(member.id), "facility": str(other_facility.id)},
            format="json",
        )
        assert resp.status_code == 400

    def test_list_isolated_by_tenant(self):
        tenant, admin, facility, member = self._ctx()
        UserFacilityPermission.objects.create(tenant=tenant, user=member, facility=facility)
        other_tenant, other_admin = _user(Tenant.Plan.PROFESIONAL)
        assert _rows(_api(other_admin).get(PERMISSIONS_URL).data) == []
