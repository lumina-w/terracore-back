import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from rest_framework.test import APIClient


@pytest.fixture
def two_tenants(db):
    tenant_a = Tenant.objects.create(name="Tenant A")
    tenant_b = Tenant.objects.create(name="Tenant B")
    return tenant_a, tenant_b


@pytest.fixture
def users(two_tenants):
    tenant_a, _ = two_tenants
    admin = User.objects.create_user(
        email="admin@a.com",
        password="pass1234",
        tenant=tenant_a,
        role=User.Role.ADMIN,
        plan=User.Plan.PROFESIONAL,
    )
    operator = User.objects.create_user(
        email="operator@a.com",
        password="pass1234",
        tenant=tenant_a,
        role=User.Role.OPERATOR,
        plan=User.Plan.PROFESIONAL,
    )
    readonly = User.objects.create_user(
        email="readonly@a.com",
        password="pass1234",
        tenant=tenant_a,
        role=User.Role.READONLY,
        plan=User.Plan.PROFESIONAL,
    )
    return admin, operator, readonly


@pytest.fixture
def auth_client():
    def _make(user):
        token = CustomTokenObtainPairSerializer.get_token(user)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
        return client

    return _make
