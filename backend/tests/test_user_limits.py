"""Tests for per-plan user creation limits in UserListCreateView."""

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant

USERS_URL = "/api/v1/auth/users/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _tenant_with_users(plan, total):
    """Create a tenant on `plan` with `total` users in total, admin included."""
    tenant = Tenant.objects.create(name=f"Farm-{plan}-{total}", plan=plan)
    admin = User.objects.create_user(
        email=f"admin-{plan}-{total}@farm.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    for i in range(total - 1):
        User.objects.create_user(
            email=f"op-{plan}-{total}-{i}@farm.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.OPERATOR,
        )
    return tenant, admin


@pytest.mark.django_db
def test_profesional_blocked_at_ten_users():
    _, admin = _tenant_with_users(Tenant.Plan.PROFESIONAL, total=10)
    resp = _client(admin).post(
        USERS_URL,
        {
            "full_name": "New",
            "email": "new@farm.com",
            "role": User.Role.OPERATOR,
            "phone": "+57 3001234567",
            "position": "Operario",
            "documento_tipo": "CC",
            "documento": "1032000000",
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["limit"] == 10
    assert resp.data["plan"] == "PROFESIONAL"


@pytest.mark.django_db
def test_profesional_allowed_below_ten_users():
    _, admin = _tenant_with_users(Tenant.Plan.PROFESIONAL, total=9)
    resp = _client(admin).post(
        USERS_URL,
        {
            "full_name": "New",
            "email": "new@farm.com",
            "role": User.Role.OPERATOR,
            "phone": "+57 3001234567",
            "position": "Operario",
            "documento_tipo": "CC",
            "documento": "1032000000",
        },
        format="json",
    )
    assert resp.status_code == 201


@pytest.mark.django_db
def test_semilla_still_blocked_at_five_users():
    _, admin = _tenant_with_users(Tenant.Plan.SEMILLA, total=5)
    resp = _client(admin).post(
        USERS_URL,
        {"full_name": "New", "email": "new@farm.com", "role": User.Role.OPERATOR},
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["limit"] == 5
