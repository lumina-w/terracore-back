import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.fields import TenantScopedPrimaryKeyRelatedField
from core.models import Tenant
from facilities.models import Facility
from inventory.models import Supply
from production.serializers import ProductionBatchSerializer


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


@pytest.fixture
def two_farms(db):
    a = Tenant.objects.create(name="Finca A")
    b = Tenant.objects.create(name="Finca B")
    admin_a = User.objects.create_user(
        email="a@a.com",
        password="Str0ng!passw0rd",
        tenant=a,
        role=User.Role.ADMIN,
    )
    user_b = User.objects.create_user(
        email="b@b.com",
        password="Str0ng!passw0rd",
        tenant=b,
        role=User.Role.OPERATOR,
    )
    return a, b, admin_a, user_b


@pytest.mark.django_db
class TestTenantScopedFieldResolvesOnlyOwnTenant:
    def test_responsible_from_another_tenant_is_rejected(self, two_farms):
        _, _, admin_a, user_b = two_farms

        class _Req:
            tenant = admin_a.tenant

        serializer = ProductionBatchSerializer(
            data={
                "date": "2026-01-10",
                "product_type": "leche",
                "quantity": "10",
                "unit": "L",
                "responsible": str(user_b.pk),
            },
            context={"request": _Req()},
        )
        assert serializer.is_valid() is False
        assert "responsible" in serializer.errors

    def test_responsible_from_own_tenant_is_accepted(self, two_farms):
        _, _, admin_a, _ = two_farms

        class _Req:
            tenant = admin_a.tenant

        facility = Facility.objects.create(tenant=admin_a.tenant, name="Sede A")
        cow = Animal.objects.create(
            tenant=admin_a.tenant,
            facility=facility,
            code="BOV-001",
            name="Lola",
            type="bovino",
            breed="Criolla",
            sex="hembra",
            birth_date="2020-01-01",
            weight_kg="300",
            purchase_price="0",
            location="Potrero 1",
        )
        serializer = ProductionBatchSerializer(
            data={
                "date": "2026-01-10",
                "animals": [str(cow.pk)],
                "location": "Potrero 1",
                "product_type": "leche",
                "quantity": "10",
                "unit": "L",
                "facility": str(facility.pk),
                "cost": "0",
                "sale_price": "0",
                "hours_worked": "0",
                "responsible": str(admin_a.pk),
            },
            context={"request": _Req()},
        )
        assert serializer.is_valid(), serializer.errors


@pytest.mark.django_db
class TestTenantScopedFieldFailsClosed:
    def test_no_tenant_in_context_resolves_nothing(self, two_farms):
        _, _, admin_a, _ = two_farms

        class _Req:
            tenant = None

        field = TenantScopedPrimaryKeyRelatedField(queryset=User.objects.all())
        field._context = {"request": _Req()}
        assert field.get_queryset().count() == 0

    def test_missing_request_resolves_nothing(self, two_farms):
        field = TenantScopedPrimaryKeyRelatedField(queryset=User.objects.all())
        field._context = {}
        assert field.get_queryset().count() == 0


@pytest.mark.django_db
class TestFinanceTenantFkFailsClosed:
    def test_validator_rejects_when_request_has_no_tenant(self, two_farms):
        from rest_framework import serializers as drf

        from finance.serializers import _validate_tenant_fk

        tenant_a, _, _, _ = two_farms
        supply = Supply.objects.create(tenant=tenant_a, name="Sal", quantity=1, unit="kg")

        class _S:
            context = {"request": type("R", (), {"tenant": None})()}

        with pytest.raises(drf.ValidationError):
            _validate_tenant_fk(_S(), supply)


@pytest.mark.django_db
class TestSyncRequiresTenant:
    def test_user_without_tenant_gets_403_not_empty_payload(self, two_farms):
        orphan = User.objects.create_user(
            email="orphan@x.com", password="Str0ng!passw0rd", tenant=None
        )
        client = APIClient()
        client.force_authenticate(user=orphan)
        resp = client.get("/api/v1/sync/")
        assert resp.status_code == 403


@pytest.mark.django_db
class TestUserCreationDoesNotReturnPassword:
    def test_response_has_no_plaintext_password(self, two_farms):
        _, _, admin_a, _ = two_farms
        resp = _client(admin_a).post(
            "/api/v1/auth/users/",
            {"full_name": "Nuevo", "email": "nuevo@a.com", "role": "operator"},
            format="json",
        )
        assert resp.status_code == 201
        assert "temp_password" not in resp.data
        assert "password" not in str(resp.data).lower()

    def test_created_user_cannot_log_in_until_they_set_a_password(self, two_farms):
        _, _, admin_a, _ = two_farms
        _client(admin_a).post(
            "/api/v1/auth/users/",
            {"full_name": "Nuevo", "email": "nuevo2@a.com", "role": "operator"},
            format="json",
        )
        created = User.objects.get(email="nuevo2@a.com")
        assert created.has_usable_password() is False

    def test_invitation_token_is_created(self, two_farms):
        from accounts.models import PasswordResetToken

        _, _, admin_a, _ = two_farms
        _client(admin_a).post(
            "/api/v1/auth/users/",
            {"full_name": "Nuevo", "email": "nuevo3@a.com", "role": "operator"},
            format="json",
        )
        created = User.objects.get(email="nuevo3@a.com")
        assert PasswordResetToken.objects.filter(user=created).exists()
