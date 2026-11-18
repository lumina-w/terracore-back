"""POST /inventory/tools/bulk-delete/: same contract as supplies/bulk-delete/."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from inventory.models import Tool

URL = "/api/v1/inventory/tools/bulk-delete/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _user(plan="profesional", role=User.Role.ADMIN, email="a@farm.com"):
    tenant = Tenant.objects.create(name=f"Farm {email}", plan=plan)
    return tenant, User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=role
    )


@pytest.mark.django_db
class TestToolBulkDelete:
    def test_admin_soft_deletes_every_selected_tool(self):
        tenant, user = _user()
        a = Tool.objects.create(tenant=tenant, name="Pala", code="HER-001")
        b = Tool.objects.create(tenant=tenant, name="Pica", code="HER-002")
        keep = Tool.objects.create(tenant=tenant, name="Rastrillo", code="HER-003")

        resp = _client(user).post(URL, {"ids": [str(a.pk), str(b.pk)]}, format="json")

        assert resp.status_code == 200
        assert resp.data["deleted_count"] == 2
        a.refresh_from_db()
        b.refresh_from_db()
        keep.refresh_from_db()
        assert a.deleted_at is not None and b.deleted_at is not None
        assert keep.deleted_at is None

    def test_an_unknown_id_deletes_nothing(self):
        tenant, user = _user()
        a = Tool.objects.create(tenant=tenant, name="Pala", code="HER-001")
        _, other = _user(email="b@farm.com")
        foreign = Tool.objects.create(tenant=other.tenant, name="Ajena", code="HER-009")

        resp = _client(user).post(URL, {"ids": [str(a.pk), str(foreign.pk)]}, format="json")

        assert resp.status_code == 400
        a.refresh_from_db()
        assert a.deleted_at is None

    def test_operator_is_refused(self):
        tenant, user = _user(role=User.Role.OPERATOR)
        a = Tool.objects.create(tenant=tenant, name="Pala", code="HER-001")
        assert _client(user).post(URL, {"ids": [str(a.pk)]}, format="json").status_code == 403

    def test_semilla_is_refused(self):
        tenant, user = _user(plan="semilla")
        a = Tool.objects.create(tenant=tenant, name="Pala", code="HER-001")
        assert _client(user).post(URL, {"ids": [str(a.pk)]}, format="json").status_code == 403
