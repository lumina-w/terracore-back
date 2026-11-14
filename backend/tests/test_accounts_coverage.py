"""`manage.py seed_demo_users`: the local-only fixture that creates one demo
user per role on a shared tenant."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.management.commands.seed_demo_users import DEMO_USERS, TENANT_NAME
from accounts.models import User
from core.models import Company, Tenant

pytestmark = pytest.mark.django_db


def _seed(*args):
    out = StringIO()
    call_command("seed_demo_users", *args, stdout=out)
    return out.getvalue()


def test_refuses_to_run_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG=False"):
        _seed()
    assert not Tenant.objects.filter(name=TENANT_NAME).exists()


def test_creates_one_user_per_role_on_a_semilla_trial_tenant(settings):
    settings.DEBUG = True
    output = _seed("--password", "OtraClave123!")

    tenant = Tenant.objects.get(name=TENANT_NAME)
    assert tenant.plan == Tenant.Plan.SEMILLA
    users = {u.email: u for u in User.objects.filter(tenant=tenant)}
    assert {email: role for email, _, role in DEMO_USERS} == {
        email: u.role for email, u in users.items()
    }
    admin = users["admin@demo.com"]
    assert admin.check_password("OtraClave123!")
    assert admin.is_active
    assert Company.objects.get(tenant=tenant).owner == admin
    assert "Demo users ready. Password: OtraClave123!" in output


def test_second_run_leaves_existing_users_untouched(settings):
    settings.DEBUG = True
    _seed()
    admin = User.objects.get(email="admin@demo.com")
    admin.set_password("Cambiada123!")
    admin.save()

    output = _seed()
    assert "already existed" in output
    assert "admin@demo.com: already exists, left untouched." in output
    admin.refresh_from_db()
    assert admin.check_password("Cambiada123!")
    assert Company.objects.filter(tenant__name=TENANT_NAME).count() == 1


def test_reset_recreates_the_tenant(settings):
    settings.DEBUG = True
    _seed()
    old_tenant_id = Tenant.objects.get(name=TENANT_NAME).pk

    output = _seed("--reset")
    assert f"Deleted tenant '{TENANT_NAME}'" in output
    new_tenant = Tenant.objects.get(name=TENANT_NAME)
    assert new_tenant.pk != old_tenant_id
    assert User.objects.filter(tenant=new_tenant).count() == len(DEMO_USERS)
