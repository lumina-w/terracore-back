from datetime import date
from decimal import Decimal

import pytest
from accounts.models import User
from animals.models import Animal
from core.models import Tenant
from django.db import IntegrityError
from django.db.models import ProtectedError
from sedes.models import Sede, UserSedePermission


def _make_animal(tenant, code="A-1", **kwargs):
    defaults = {
        "name": "Test",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": date(2020, 1, 15),
        "weight_kg": Decimal("500.00"),
        "location": "Establo Norte",
        "purchase_price": Decimal("2000000.00"),
    }
    defaults.update(kwargs)
    return Animal.objects.create(tenant=tenant, code=code, **defaults)


@pytest.mark.django_db
class TestSedeModel:
    def test_create_sede_defaults(self):
        tenant = Tenant.objects.create(name="T")
        sede = Sede.objects.create(tenant=tenant, nombre="Finca La Esperanza")
        assert sede.tipo == Sede.Tipo.FINCA
        assert sede.is_active is True
        assert sede.direccion == ""
        assert sede.version == 1
        assert sede.deleted_at is None

    def test_nombre_unique_per_tenant(self):
        tenant = Tenant.objects.create(name="T")
        Sede.objects.create(tenant=tenant, nombre="Finca 1")
        with pytest.raises(IntegrityError):
            Sede.objects.create(tenant=tenant, nombre="Finca 1")

    def test_same_nombre_different_tenant_ok(self):
        t1 = Tenant.objects.create(name="T1")
        t2 = Tenant.objects.create(name="T2")
        Sede.objects.create(tenant=t1, nombre="Finca 1")
        Sede.objects.create(tenant=t2, nombre="Finca 1")
        assert Sede.objects.count() == 2

    def test_soft_delete(self):
        tenant = Tenant.objects.create(name="T")
        sede = Sede.objects.create(tenant=tenant, nombre="Finca 1")
        sede.soft_delete()
        sede.refresh_from_db()
        assert sede.deleted_at is not None
        assert sede.version == 2


@pytest.mark.django_db
class TestAnimalSedeFK:
    def test_animal_sede_optional(self):
        tenant = Tenant.objects.create(name="T")
        animal = _make_animal(tenant)
        assert animal.sede is None
        assert animal.location == "Establo Norte"

    def test_animal_links_sede(self):
        tenant = Tenant.objects.create(name="T")
        sede = Sede.objects.create(tenant=tenant, nombre="Finca 1")
        animal = _make_animal(tenant, sede=sede)
        assert animal.sede == sede
        assert sede.animals.count() == 1

    def test_sede_delete_protected_with_animals(self):
        tenant = Tenant.objects.create(name="T")
        sede = Sede.objects.create(tenant=tenant, nombre="Finca 1")
        _make_animal(tenant, sede=sede)
        with pytest.raises(ProtectedError):
            sede.delete()


@pytest.mark.django_db
class TestUserSedePermission:
    def _setup(self):
        tenant = Tenant.objects.create(name="T")
        user = User.objects.create_user(
            email="u@a.com", password="pass1234", tenant=tenant
        )
        sede = Sede.objects.create(tenant=tenant, nombre="Finca 1")
        return tenant, user, sede

    def test_create_defaults_role_readonly(self):
        tenant, user, sede = self._setup()
        perm = UserSedePermission.objects.create(tenant=tenant, user=user, sede=sede)
        assert perm.role == User.Role.READONLY

    def test_unique_user_sede(self):
        tenant, user, sede = self._setup()
        UserSedePermission.objects.create(tenant=tenant, user=user, sede=sede)
        with pytest.raises(IntegrityError):
            UserSedePermission.objects.create(tenant=tenant, user=user, sede=sede)

    def test_reverse_relations(self):
        tenant, user, sede = self._setup()
        UserSedePermission.objects.create(
            tenant=tenant, user=user, sede=sede, role=User.Role.ADMIN
        )
        assert user.sede_permissions.count() == 1
        assert sede.user_permissions.count() == 1
