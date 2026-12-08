"""drf-spectacular schema, Swagger UI and ReDoc: Lúmina W staff (is_staff) only."""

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


@pytest.mark.django_db
@pytest.mark.parametrize("url", DOC_URLS)
def test_non_staff_session_rejected(url, tenant):
    user = User.objects.create_user(
        email="member@docs.co", password="Pass1234!", tenant=tenant, role="admin"
    )
    resp = _session_client(user).get(url)
    assert resp.status_code == 403


CDN_HOSTS = ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com", "fonts.googleapis.com")


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["/api/v1/docs/", "/api/v1/redoc/"])
def test_docs_html_loads_assets_from_static_not_cdn(url):
    user = User.objects.create_user(email="assets@docs.co", password="Pass1234!", is_staff=True)
    resp = _session_client(user).get(url)
    html = resp.content.decode()
    assert resp.status_code == 200
    assert not [host for host in CDN_HOSTS if host in html]
    assert "/static/drf_spectacular_sidecar/" in html


@pytest.mark.django_db
def test_served_schema_has_no_internal_paths():
    user = User.objects.create_user(email="paths@docs.co", password="Pass1234!", is_staff=True)
    resp = _session_client(user).get("/api/v1/schema/", HTTP_ACCEPT="application/json")
    paths = resp.json()["paths"]
    assert paths
    assert not [path for path in paths if "/internal/" in path]


def test_internal_endpoints_hook_is_registered_and_filters():
    from django.conf import settings

    from core.openapi import exclude_internal_endpoints

    hooks = settings.SPECTACULAR_SETTINGS["PREPROCESSING_HOOKS"]
    assert "core.openapi.exclude_internal_endpoints" in hooks
    endpoints = [
        ("/api/v1/animals/", "", "GET", None),
        ("/api/v1/internal/commercial/accounts/", "", "GET", None),
        ("/internal/commercial/plans/", "", "POST", None),
    ]
    kept = exclude_internal_endpoints(endpoints)
    assert [e[0] for e in kept] == ["/api/v1/animals/"]
