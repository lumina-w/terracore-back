"""El admin tiene acceso a todas las sedes del tenant sin permisos explícitos."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from facilities.services import permitted_facility_ids

STATEMENTS_URL = "/api/v1/finance/statements/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


@pytest.fixture
def world(db):
    tenant = Tenant.objects.create(name="Finca Sedes", plan="enterprise")
    admin = User.objects.create_user(
        email="admin@sedes.com", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    operator = User.objects.create_user(
        email="op@sedes.com", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    return tenant, admin, operator


@pytest.mark.django_db
class TestAdminSeesEverySede:
    def test_admin_without_rows_is_not_restricted(self, world):
        _, admin, _ = world
        assert permitted_facility_ids(admin) is None

    def test_admin_with_a_stray_permission_row_is_still_not_restricted(self, world):
        tenant, admin, _ = world
        fac = Facility.objects.create(tenant=tenant, name="A")
        UserFacilityPermission.objects.create(tenant=tenant, user=admin, facility=fac)
        assert permitted_facility_ids(admin) is None

    def test_operator_with_a_row_stays_restricted(self, world):
        tenant, _, operator = world
        fac = Facility.objects.create(tenant=tenant, name="A")
        UserFacilityPermission.objects.create(tenant=tenant, user=operator, facility=fac)
        assert permitted_facility_ids(operator) == {fac.pk}

    def test_admin_writes_into_a_brand_new_facility(self, world):
        tenant, admin, _ = world
        client = _client(admin)
        fac_id = client.post("/api/v1/facilities/", {"name": "Recién creada"}, format="json").data[
            "id"
        ]
        resp = client.post(
            "/api/v1/animals/",
            {
                "code": "N1",
                "name": "Nuevo",
                "type": "bovino",
                "breed": "h",
                "birth_date": "2021-01-01",
                "weight_kg": "300",
                "location": "x",
                "purchase_price": "1000",
                "facility": fac_id,
            },
            format="json",
        )
        assert resp.status_code == 201
        listing = client.get("/api/v1/animals/")
        rows = listing.data["results"] if isinstance(listing.data, dict) else listing.data
        assert [r["code"] for r in rows] == ["N1"]

    def test_admin_with_a_permission_row_still_reads_the_statements(self, world):
        tenant, admin, _ = world
        fac = Facility.objects.create(tenant=tenant, name="A")
        Facility.objects.create(tenant=tenant, name="B")
        UserFacilityPermission.objects.create(tenant=tenant, user=admin, facility=fac)
        assert _client(admin).get(STATEMENTS_URL).status_code == 200

    def test_restricted_operator_cannot_read_the_statements(self, world):
        tenant, _, operator = world
        fac = Facility.objects.create(tenant=tenant, name="A")
        UserFacilityPermission.objects.create(tenant=tenant, user=operator, facility=fac)
        assert _client(operator).get(STATEMENTS_URL).status_code == 403

    def test_permission_list_exposes_the_role(self, world):
        tenant, _, operator = world
        admin = world[1]
        fac = Facility.objects.create(tenant=tenant, name="A")
        UserFacilityPermission.objects.create(tenant=tenant, user=operator, facility=fac)
        resp = _client(admin).get("/api/v1/facilities/permissions/")
        rows = resp.data["results"] if isinstance(resp.data, dict) else resp.data
        assert rows[0]["user_role"] == "operator"
        assert rows[0]["has_all_access"] is False
