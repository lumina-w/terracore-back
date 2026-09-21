import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant


@pytest.fixture(autouse=True)
def _clear_cache():
    """El throttling de DRF vive en caché; sin esto el conteo de un test
    contamina al siguiente y los fallos dependen del orden de ejecución."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def two_tenants(db):
    tenant_a = Tenant.objects.create(name="Tenant A")
    tenant_b = Tenant.objects.create(name="Tenant B")
    return tenant_a, tenant_b


@pytest.fixture
def users(two_tenants):
    tenant_a, _ = two_tenants
    if tenant_a.plan != "profesional":
        tenant_a.plan = "profesional"
        tenant_a.save(update_fields=["plan"])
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
