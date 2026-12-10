import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from accounts.models import User
from billing.models import Payment
from commercial.metrics import monthly_recurring_revenue
from console.access import OPS_CONSOLE_GROUP
from core.models import Tenant
from facilities.models import Facility

LIST_URL = reverse("console:tenant-list")


def _user(email, **kwargs):
    return User.objects.create_user(email=email, password="Pass1234!", **kwargs)


def _session_client(user):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def tenant(db):
    return Tenant.objects.create(name="Console Farm", plan="profesional")


@pytest.mark.django_db
class TestOpsConsoleGroup:
    def test_group_created_by_migration(self):
        assert Group.objects.filter(name=OPS_CONSOLE_GROUP).exists()


@pytest.mark.django_db
class TestConsoleAccess:
    def test_anonymous_redirected_to_login(self):
        resp = Client().get(LIST_URL)
        assert resp.status_code == 302
        assert reverse("admin:login") in resp.url

    def test_staff_without_group_forbidden(self):
        user = _user("staff@a.com", is_staff=True)
        resp = _session_client(user).get(LIST_URL)
        assert resp.status_code == 403

    def test_superuser_allowed(self, tenant):
        user = _user("root@a.com", is_staff=True, is_superuser=True)
        resp = _session_client(user).get(LIST_URL)
        assert resp.status_code == 200
        assert tenant.name in resp.content.decode()

    def test_ops_group_member_allowed(self, tenant):
        user = _user("ops@a.com")
        group, _ = Group.objects.get_or_create(name=OPS_CONSOLE_GROUP)
        user.groups.add(group)
        resp = _session_client(user).get(LIST_URL)
        assert resp.status_code == 200
        assert tenant.name in resp.content.decode()

    def test_detail_visible_for_ops_member(self, tenant):
        user = _user("ops2@a.com")
        user.groups.add(Group.objects.get(name=OPS_CONSOLE_GROUP))
        url = reverse("console:tenant-detail", args=[tenant.pk])
        resp = _session_client(user).get(url)
        assert resp.status_code == 200
        assert tenant.name in resp.content.decode()


@pytest.mark.django_db
class TestReadOnlyNoMutations:
    """El panel es de consulta: ningun endpoint acepta POST de creacion,
    edicion o borrado. ListView/DetailView solo permiten metodos seguros."""

    def _superuser_client(self):
        return _session_client(_user("root2@a.com", is_staff=True, is_superuser=True))

    def test_post_to_list_not_allowed(self):
        resp = self._superuser_client().post(LIST_URL, {"name": "Hack Farm"})
        assert resp.status_code == 405

    def test_post_to_detail_not_allowed(self, tenant):
        url = reverse("console:tenant-detail", args=[tenant.pk])
        resp = self._superuser_client().post(url, {"name": "Nuevo"})
        assert resp.status_code == 405

    def test_delete_to_detail_not_allowed(self, tenant):
        url = reverse("console:tenant-detail", args=[tenant.pk])
        resp = self._superuser_client().delete(url)
        assert resp.status_code == 405

    def test_no_mutation_urls_registered(self):
        for name in ("tenant-create", "tenant-update", "tenant-delete"):
            with pytest.raises(Exception):
                reverse(f"console:{name}")


@pytest.mark.django_db
class TestConsoleContent:
    def _superuser_client(self):
        return _session_client(_user("root3@a.com", is_staff=True, is_superuser=True))

    def test_mrr_total_counts_only_paying_tenants(self):
        a = Tenant.objects.create(name="A", plan="semilla", billing_status="active")
        b = Tenant.objects.create(
            name="B", plan="enterprise", billing_status="past_due", custom_price_cents=2_000_000_00
        )
        Tenant.objects.create(name="C", plan="profesional")
        Tenant.objects.create(name="D", plan="semilla", billing_status="cancelled")
        expected = monthly_recurring_revenue(a) + monthly_recurring_revenue(b)
        resp = self._superuser_client().get(LIST_URL)
        assert resp.context["mrr_total"] == expected

    def test_usage_section_shows_unavailable_text(self, tenant):
        url = reverse("console:tenant-detail", args=[tenant.pk])
        resp = self._superuser_client().get(url)
        assert "No disponible: no existe modelo de uso todavía" in resp.content.decode()

    def test_detail_lists_users_facilities_and_payments(self, tenant):
        _user("member@a.com", tenant=tenant, role=User.Role.OPERATOR)
        Facility.objects.create(tenant=tenant, name="Finca Central", type=Facility.Type.FARM)
        Payment.objects.create(
            tenant=tenant,
            amount_in_cents=1_800_000_00,
            status=Payment.Status.APPROVED,
            wompi_reference="ref-console-1",
            period_start="2026-07-01",
            period_end="2026-07-31",
        )
        url = reverse("console:tenant-detail", args=[tenant.pk])
        resp = self._superuser_client().get(url)
        body = resp.content.decode()
        assert "member@a.com" in body
        assert "Finca Central" in body
        assert "Aprobado" in body
