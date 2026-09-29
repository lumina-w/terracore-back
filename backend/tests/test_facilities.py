from datetime import date
from decimal import Decimal

import pytest
from django.db import IntegrityError
from django.db.models import ProtectedError

from accounts.models import User
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission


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
class TestFacilityModel:
    def test_create_facility_defaults(self):
        tenant = Tenant.objects.create(name="T")
        facility = Facility.objects.create(tenant=tenant, name="Finca La Esperanza")
        assert facility.type == Facility.Type.FARM
        assert facility.is_active is True
        assert facility.address == ""
        assert facility.version == 1
        assert facility.deleted_at is None

    def test_name_unique_per_tenant(self):
        tenant = Tenant.objects.create(name="T")
        Facility.objects.create(tenant=tenant, name="Finca 1")
        with pytest.raises(IntegrityError):
            Facility.objects.create(tenant=tenant, name="Finca 1")

    def test_name_is_free_again_once_soft_deleted(self):
        tenant = Tenant.objects.create(name="T")
        Facility.objects.create(tenant=tenant, name="Finca 1").soft_delete()
        Facility.objects.create(tenant=tenant, name="Finca 1")
        # El nuevo sigue reservando el nombre entre las sedes vigentes.
        with pytest.raises(IntegrityError):
            Facility.objects.create(tenant=tenant, name="Finca 1")

    def test_several_deleted_facilities_can_share_a_name(self):
        tenant = Tenant.objects.create(name="T")
        for _ in range(3):
            Facility.objects.create(tenant=tenant, name="Finca 1").soft_delete()
        assert Facility.objects.filter(tenant=tenant, name="Finca 1").count() == 3

    def test_same_name_different_tenant_ok(self):
        t1 = Tenant.objects.create(name="T1")
        t2 = Tenant.objects.create(name="T2")
        Facility.objects.create(tenant=t1, name="Finca 1")
        Facility.objects.create(tenant=t2, name="Finca 1")
        assert Facility.objects.count() == 2

    def test_soft_delete(self):
        tenant = Tenant.objects.create(name="T")
        facility = Facility.objects.create(tenant=tenant, name="Finca 1")
        facility.soft_delete()
        facility.refresh_from_db()
        assert facility.deleted_at is not None
        assert facility.version == 2


@pytest.mark.django_db
class TestAnimalFacilityFK:
    def test_animal_facility_optional(self):
        tenant = Tenant.objects.create(name="T")
        animal = _make_animal(tenant)
        assert animal.facility is None
        assert animal.location == "Establo Norte"

    def test_animal_links_facility(self):
        tenant = Tenant.objects.create(name="T")
        facility = Facility.objects.create(tenant=tenant, name="Finca 1")
        animal = _make_animal(tenant, facility=facility)
        assert animal.facility == facility
        assert facility.animals.count() == 1

    def test_facility_delete_protected_with_animals(self):
        tenant = Tenant.objects.create(name="T")
        facility = Facility.objects.create(tenant=tenant, name="Finca 1")
        _make_animal(tenant, facility=facility)
        with pytest.raises(ProtectedError):
            facility.delete()


@pytest.mark.django_db
class TestUserFacilityPermission:
    def _setup(self):
        tenant = Tenant.objects.create(name="T")
        user = User.objects.create_user(email="u@a.com", password="pass1234", tenant=tenant)
        facility = Facility.objects.create(tenant=tenant, name="Finca 1")
        return tenant, user, facility

    def test_create_defaults_role_readonly(self):
        tenant, user, facility = self._setup()
        perm = UserFacilityPermission.objects.create(tenant=tenant, user=user, facility=facility)
        assert perm.role == User.Role.READONLY

    def test_unique_user_facility(self):
        tenant, user, facility = self._setup()
        UserFacilityPermission.objects.create(tenant=tenant, user=user, facility=facility)
        with pytest.raises(IntegrityError):
            UserFacilityPermission.objects.create(tenant=tenant, user=user, facility=facility)

    def test_reverse_relations(self):
        tenant, user, facility = self._setup()
        UserFacilityPermission.objects.create(
            tenant=tenant, user=user, facility=facility, role=User.Role.ADMIN
        )
        assert user.facility_permissions.count() == 1
        assert facility.user_permissions.count() == 1
