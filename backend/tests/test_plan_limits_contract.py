"""Topes por plan: error con clave estable y límites en /billing/status/."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from facilities.models import Facility

STATUS_URL = "/api/v1/billing/status/"
USERS_URL = "/api/v1/auth/users/"
FACILITIES_URL = "/api/v1/facilities/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _tenant(plan, users=1, facilities=0):
    tenant = Tenant.objects.create(name=f"T-{plan}-{users}-{facilities}", plan=plan)
    admin = User.objects.create_user(
        email=f"a-{plan}-{users}-{facilities}@t.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    for i in range(users - 1):
        User.objects.create_user(
            email=f"u{i}-{plan}-{users}-{facilities}@t.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
    for i in range(facilities):
        Facility.objects.create(tenant=tenant, name=f"F{i}")
    return tenant, admin


@pytest.mark.django_db
class TestStatusLimits:
    def test_semilla(self):
        _, admin = _tenant("semilla", users=3, facilities=1)
        data = _client(admin).get(STATUS_URL).data
        assert data["limits"]["users"] == {
            "limit": 5,
            "used": 3,
            "remaining": 2,
            "reached": False,
            "next_plan": "profesional",
        }
        assert data["limits"]["facilities"]["reached"] is True
        assert data["limits"]["facilities"]["limit"] == 1
        assert data["tools_enabled"] is False

    def test_profesional(self):
        _, admin = _tenant("profesional", users=2)
        data = _client(admin).get(STATUS_URL).data
        assert data["limits"]["users"]["limit"] == 10
        assert data["limits"]["facilities"]["limit"] == 5
        assert data["limits"]["users"]["next_plan"] == "enterprise"
        assert data["tools_enabled"] is True

    def test_import_limits_are_the_ones_the_parser_enforces(self, monkeypatch):
        # El cliente aplica estos topes antes de subir un Excel. Salen de las
        # mismas constantes que usa `core/spreadsheet.py`, no de una copia.
        from core import spreadsheet

        _, admin = _tenant("semilla")
        assert _client(admin).get(STATUS_URL).data["import_limits"] == {
            "max_file_bytes": spreadsheet.MAX_XLSX_BYTES,
            "max_unpacked_bytes": spreadsheet.MAX_XLSX_UNPACKED_BYTES,
            "max_rows": spreadsheet.MAX_IMPORT_ROWS,
            "max_columns": spreadsheet.MAX_IMPORT_COLUMNS,
        }

        monkeypatch.setattr(spreadsheet, "MAX_IMPORT_ROWS", 10)
        assert _client(admin).get(STATUS_URL).data["import_limits"]["max_rows"] == 10

    def test_enterprise_has_no_cap(self):
        _, admin = _tenant("enterprise", users=2)
        data = _client(admin).get(STATUS_URL).data
        assert data["limits"]["users"]["limit"] is None
        assert data["limits"]["users"]["remaining"] is None
        assert data["limits"]["users"]["reached"] is False
        assert data["limits"]["users"]["next_plan"] is None


@pytest.mark.django_db
class TestLimitErrors:
    def test_user_limit_has_a_stable_code(self):
        _, admin = _tenant("semilla", users=5)
        resp = _client(admin).post(
            USERS_URL, {"full_name": "X", "email": "x@t.com", "role": "operator"}, format="json"
        )
        assert resp.status_code == 400
        assert resp.data["code"] == "plan_limit_reached"
        assert resp.data["resource"] == "users"
        assert resp.data["limit"] == 5
        assert resp.data["next_plan"] == "profesional"
        assert "Profesional" in resp.data["detail"]

    def test_facility_limit_has_a_stable_code(self):
        _, admin = _tenant("semilla", users=1, facilities=1)
        resp = _client(admin).post(FACILITIES_URL, {"name": "Otra"}, format="json")
        assert resp.status_code == 400
        assert resp.data["code"] == "plan_limit_reached"
        assert resp.data["resource"] == "facilities"
        assert resp.data["limit"] == 1
        assert resp.data["next_plan"] == "profesional"
        assert resp.data["current_count"] == 1

    def test_profesional_facility_limit_points_to_enterprise(self):
        _, admin = _tenant("profesional", users=1, facilities=5)
        resp = _client(admin).post(FACILITIES_URL, {"name": "Otra"}, format="json")
        assert resp.status_code == 400
        assert resp.data["next_plan"] == "enterprise"

    def test_enterprise_never_hits_a_limit(self):
        _, admin = _tenant("enterprise", users=1, facilities=8)
        assert _client(admin).post(FACILITIES_URL, {"name": "N"}, format="json").status_code == 201


@pytest.mark.django_db
def test_tools_endpoint_requires_profesional():
    _, semilla_admin = _tenant("semilla")
    resp = _client(semilla_admin).get("/api/v1/inventory/tools/")
    assert resp.status_code == 403
    assert resp.data["code"] == "module_not_available"
    assert resp.data["required_plan"] == "profesional"
    assert resp.data["current_plan"] == "semilla"
