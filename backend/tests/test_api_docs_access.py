"""schema/docs/redoc de drf-spectacular: solo personal interno (is_staff)."""

import pytest
from django.test import Client
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

DOC_URLS = ["/api/v1/schema/", "/api/v1/docs/", "/api/v1/redoc/"]


def _jwt_client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _session_client(user):
    c = Client()
    c.force_login(user)
    return c


@pytest.fixture
def tenant(db):
    return Tenant.objects.create(name="Docs Farm")


@pytest.mark.django_db
@pytest.mark.parametrize("url", DOC_URLS)
class TestApiDocsAccess:
    def test_anonymous_rejected(self, url):
        resp = APIClient().get(url)
        assert resp.status_code == 401

    def test_tenant_admin_rejected(self, url, tenant):
        user = User.objects.create_user(
            email="admin@docs.co", password="Pass1234!", tenant=tenant, role="admin"
        )
        resp = _jwt_client(user).get(url)
        assert resp.status_code == 403

    def test_staff_jwt_allowed(self, url, tenant):
        user = User.objects.create_user(
            email="staff@docs.co", password="Pass1234!", tenant=tenant, is_staff=True
        )
        resp = _jwt_client(user).get(url)
        assert resp.status_code == 200

    def test_staff_session_allowed(self, url):
        user = User.objects.create_user(email="ops@docs.co", password="Pass1234!", is_staff=True)
        resp = _session_client(user).get(url)
        assert resp.status_code == 200
