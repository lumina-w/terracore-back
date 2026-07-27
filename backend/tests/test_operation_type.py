"""Tenant.operation_type: se lee en /billing/status/ y solo el admin lo cambia."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

STATUS_URL = "/api/v1/billing/status/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.fixture
def tenant_users(db):
    tenant = Tenant.objects.create(name="Finca Mixta")
    admin = User.objects.create_user(
        email="admin@mixta.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    operator = User.objects.create_user(
        email="operator@mixta.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )
    return tenant, admin, operator


def test_defaults_to_mixta(tenant_users):
    """El default no puede esconder módulos a nadie que ya estaba operando."""
    tenant, admin, _ = tenant_users

    response = _client(admin).get(STATUS_URL)

    assert response.status_code == 200
    assert response.data["operation_type"] == "mixta"
    assert tenant.operation_type == Tenant.OperationType.MIXTA


def test_admin_changes_it_and_status_reflects_it(tenant_users):
    tenant, admin, _ = tenant_users

    patch = _client(admin).patch(
        STATUS_URL, {"operation_type": "agricola"}, format="json"
    )

    assert patch.status_code == 200
    assert patch.data["operation_type"] == "agricola"

    tenant.refresh_from_db()
    assert tenant.operation_type == "agricola"
    assert _client(admin).get(STATUS_URL).data["operation_type"] == "agricola"


def test_non_admin_cannot_change_it(tenant_users):
    tenant, _, operator = tenant_users

    response = _client(operator).patch(
        STATUS_URL, {"operation_type": "ganadera"}, format="json"
    )

    assert response.status_code == 403
    tenant.refresh_from_db()
    assert tenant.operation_type == "mixta"


def test_non_admin_still_reads_it(tenant_users):
    _, _, operator = tenant_users

    response = _client(operator).get(STATUS_URL)

    assert response.status_code == 200
    assert response.data["operation_type"] == "mixta"


def test_invalid_value_is_rejected(tenant_users):
    tenant, admin, _ = tenant_users

    response = _client(admin).patch(
        STATUS_URL, {"operation_type": "piscicola"}, format="json"
    )

    assert response.status_code == 400
    tenant.refresh_from_db()
    assert tenant.operation_type == "mixta"


def test_missing_field_is_rejected(tenant_users):
    _, admin, _ = tenant_users

    response = _client(admin).patch(STATUS_URL, {}, format="json")

    assert response.status_code == 400
