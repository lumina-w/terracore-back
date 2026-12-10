from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Company, Tenant
from notifications.models import Notification

USERS_URL = "/api/v1/auth/users/"
COMPANIES_URL = "/api/v1/auth/companies/"
ANIMALS_URL = "/api/v1/animals/"
ME_URL = "/api/v1/auth/users/me/"


def _make_tenant_and_admin(email="admin@trial.com", plan="semilla", days_left=14):
    # `Tenant.plan` no tiene valor `trial`: un trial vive con el default `semilla`.
    now = timezone.now()
    tenant = Tenant.objects.create(
        name="Trial Farm", plan=plan, trial_ends_at=now + timedelta(days=days_left)
    )
    user = User.objects.create_user(
        email=email,
        password="Pass1234!",
        tenant=tenant,
        role=User.Role.ADMIN,
        is_active=True,
        trial_status=User.TrialStatus.ACTIVE,
        subscription_status=User.SubscriptionStatus.ACTIVE,
        trial_start_date=now,
        trial_end_date=now + timedelta(days=days_left),
    )
    return tenant, user


def _auth_client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.mark.django_db
class TestTrialDuration:
    def test_trial_14_days(self):
        _, user = _make_tenant_and_admin()
        delta = user.trial_end_date - user.trial_start_date
        assert delta.days == 14

    def test_is_trial_expired_false_during_trial(self):
        _, user = _make_tenant_and_admin(days_left=10)
        assert user.is_trial_expired is False

    def test_is_trial_expired_true_after_trial(self):
        _, user = _make_tenant_and_admin(days_left=-1)
        assert user.is_trial_expired is True

    def test_me_endpoint_exposes_trial_fields(self):
        _, user = _make_tenant_and_admin()
        client = _auth_client(user)
        resp = client.get(ME_URL)
        assert resp.status_code == 200
        # El plan vive solo en `Tenant.plan` y se lee en `/billing/status/`.
        assert "plan" not in resp.data
        assert "trial_status" in resp.data
        assert "trial_end_date" in resp.data
        assert "is_trial_expired" in resp.data
        assert "days_remaining" in resp.data
        assert resp.data["is_trial_expired"] is False


@pytest.mark.django_db
class TestTrialUserLimit:
    def test_add_users_up_to_5_allowed(self):
        tenant, admin = _make_tenant_and_admin()
        for i in range(1, 5):
            User.objects.create_user(
                email=f"user{i}@trial.com",
                password="Pass1234!",
                tenant=tenant,
                role=User.Role.READONLY,
                is_active=True,
            )
        assert User.objects.filter(tenant=tenant).count() == 5

    def test_6th_user_rejected_on_trial(self):
        tenant, admin = _make_tenant_and_admin()
        client = _auth_client(admin)
        for i in range(1, 5):
            User.objects.create_user(
                email=f"worker{i}@trial.com",
                password="Pass1234!",
                tenant=tenant,
                role=User.Role.READONLY,
                is_active=True,
            )
        resp = client.post(
            USERS_URL,
            {
                "full_name": "Sixth User",
                "email": "sixth@trial.com",
                "role": "operator",
            },
        )
        assert resp.status_code == 400
        assert "5 usuarios" in resp.data["detail"]

    def test_paid_plan_can_exceed_5_users(self):
        tenant, admin = _make_tenant_and_admin(plan="profesional")
        client = _auth_client(admin)
        for i in range(1, 5):
            User.objects.create_user(
                email=f"paid{i}@profesional.com",
                password="Pass1234!",
                tenant=tenant,
                role=User.Role.READONLY,
                is_active=True,
            )
        resp = client.post(
            USERS_URL,
            {
                "full_name": "Sixth User",
                "email": "sixth@profesional.com",
                "role": "readonly",
            },
        )
        assert resp.status_code == 201, resp.data


@pytest.mark.django_db
class TestUpdateRolePlanGate:
    """PATCH sobre otro usuario debe validar el rol igual que al crear: un admin
    Semilla/trial no puede asignar Readonly. Regresion: UserUpdateSerializer no
    tenia validate_role y la vista no pasaba context={'request': request}."""

    def _target(self, tenant):
        return User.objects.create_user(
            email="target@farm.com",
            password="Pass1234!",
            tenant=tenant,
            role=User.Role.OPERATOR,
            is_active=True,
        )

    def test_semilla_admin_cannot_patch_role_to_readonly(self):
        tenant, admin = _make_tenant_and_admin(plan="semilla")
        target = self._target(tenant)
        resp = _auth_client(admin).patch(
            f"{USERS_URL}{target.id}/", {"role": "readonly"}, format="json"
        )
        assert resp.status_code == 400
        target.refresh_from_db()
        assert target.role == User.Role.OPERATOR

    def test_profesional_admin_can_patch_role_to_readonly(self):
        tenant, admin = _make_tenant_and_admin(plan="profesional")
        target = self._target(tenant)
        resp = _auth_client(admin).patch(
            f"{USERS_URL}{target.id}/", {"role": "readonly"}, format="json"
        )
        assert resp.status_code == 200
        target.refresh_from_db()
        assert target.role == User.Role.READONLY


@pytest.mark.django_db
class TestCompanyNoPlanLimit:
    """Company (datos legales del tenant) no tiene tope por plan. El límite de
    sedes por plan vive en el endpoint de Facility, no aquí."""

    def test_first_company_allowed(self):
        tenant, admin = _make_tenant_and_admin()
        client = _auth_client(admin)
        resp = client.post(
            COMPANIES_URL,
            {
                "nombre_legal": "Finca Uno",
                "nit": "900000123-2",
            },
        )
        assert resp.status_code == 201, resp.data

    def test_trial_can_create_second_company(self):
        tenant, admin = _make_tenant_and_admin()
        Company.objects.create(tenant=tenant, owner=admin, nombre_legal="Finca Uno")
        client = _auth_client(admin)
        resp = client.post(
            COMPANIES_URL,
            {
                "nombre_legal": "Finca Dos",
                "nit": "900000456-1",
            },
        )
        assert resp.status_code == 201, resp.data

    def test_paid_plan_allows_second_company(self):
        tenant, admin = _make_tenant_and_admin(plan="semilla")
        Company.objects.create(tenant=tenant, owner=admin, nombre_legal="Finca Uno")
        client = _auth_client(admin)
        resp = client.post(
            COMPANIES_URL,
            {
                "nombre_legal": "Finca Dos",
                "nit": "900000789-7",
            },
        )
        assert resp.status_code == 201, resp.data


@pytest.mark.django_db
class TestReadOnlyPostTrial:
    def _expired_admin(self):
        tenant, user = _make_tenant_and_admin(days_left=-1)
        # New flow: middleware checks Tenant.billing_status, not User.trial_status
        tenant.billing_status = "past_due"
        tenant.save(update_fields=["billing_status"])
        user.trial_status = User.TrialStatus.EXPIRED
        user.subscription_status = User.SubscriptionStatus.INACTIVE
        user.save()
        return tenant, user

    def test_get_allowed_after_trial_expires(self):
        _, user = self._expired_admin()
        client = _auth_client(user)
        resp = client.get(ANIMALS_URL)
        assert resp.status_code == 200

    def test_post_blocked_after_trial_expires(self):
        _, user = self._expired_admin()
        client = _auth_client(user)
        resp = client.post(ANIMALS_URL, {"name": "Vaca 1"})
        assert resp.status_code == 403
        assert "acceso" in resp.json()["detail"].lower()

    def test_patch_blocked_after_trial_expires(self):
        _, user = self._expired_admin()
        client = _auth_client(user)
        resp = client.patch(ME_URL, {"full_name": "Nuevo Nombre"})
        assert resp.status_code == 403

    def test_active_subscription_not_blocked(self):
        tenant, user = _make_tenant_and_admin(days_left=-1)
        # New flow: billing_status='active' means subscription is active
        tenant.billing_status = "active"
        tenant.save(update_fields=["billing_status"])
        user.trial_status = User.TrialStatus.EXPIRED
        user.subscription_status = User.SubscriptionStatus.ACTIVE
        user.save()
        client = _auth_client(user)
        resp = client.post(ANIMALS_URL, {"name": "Vaca 1"})
        assert resp.status_code != 403


@pytest.mark.django_db
class TestTrialNotifications:
    def test_notification_created_10_days_before(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin(days_left=10)
        cmd = Command()
        cmd._notify_expiring(10)
        assert Notification.objects.filter(
            recipient=user,
            type=Notification.Type.TRIAL_10_DAYS,
        ).exists()

    def test_notification_created_5_days_before(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin(days_left=5)
        cmd = Command()
        cmd._notify_expiring(5)
        assert Notification.objects.filter(
            recipient=user,
            type=Notification.Type.TRIAL_5_DAYS,
        ).exists()

    def test_no_duplicate_notification(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin(days_left=10)
        cmd = Command()
        cmd._notify_expiring(10)
        cmd._notify_expiring(10)
        count = Notification.objects.filter(
            recipient=user,
            type=Notification.Type.TRIAL_10_DAYS,
        ).count()
        assert count == 1

    def test_trial_expired_notification_and_status_update(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin(days_left=-1)
        cmd = Command()
        cmd._expire_trials()
        user.refresh_from_db()
        assert user.trial_status == "expired"
        assert user.subscription_status == "inactive"
        assert Notification.objects.filter(
            recipient=user,
            type=Notification.Type.TRIAL_EXPIRED,
        ).exists()

    def test_trial_dates_come_from_the_tenant_not_the_user(self):
        """The user's copy can drift; the tenant's trial is the one that ends."""
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin(days_left=10)
        User.objects.filter(pk=user.pk).update(
            trial_status=User.TrialStatus.EXPIRED,
            trial_end_date=timezone.now() + timedelta(days=40),
        )
        Command()._notify_expiring(10)
        assert Notification.objects.filter(
            recipient=user, type=Notification.Type.TRIAL_10_DAYS
        ).exists()

    def test_no_expiry_notice_once_the_tenant_left_the_trial(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin(days_left=-1)
        Tenant.objects.filter(pk=tenant.pk).update(billing_status="active")
        Command()._expire_trials()
        assert not Notification.objects.filter(
            recipient=user, type=Notification.Type.TRIAL_EXPIRED
        ).exists()


@pytest.mark.django_db
class TestPlanRecommendation:
    def test_recommend_semilla_for_small_usage(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin()
        cmd = Command()
        rec = cmd._recommend_plan(user)
        assert rec == "SEMILLA"

    def test_recommend_profesional_for_large_user_count(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin()
        for i in range(1, 6):
            User.objects.create_user(
                email=f"extra{i}@farm.com",
                password="Pass1234!",
                tenant=tenant,
                role=User.Role.READONLY,
                is_active=True,
            )
        cmd = Command()
        rec = cmd._recommend_plan(user)
        assert rec == "PROFESIONAL"

    def test_recommend_profesional_for_multiple_companies(self):
        from core.management.commands.check_trial_notifications import Command

        tenant, user = _make_tenant_and_admin()
        Company.objects.create(tenant=tenant, owner=user, nombre_legal="Finca A", nit="NIT-A")
        Company.objects.create(tenant=tenant, owner=user, nombre_legal="Finca B", nit="NIT-B")
        cmd = Command()
        rec = cmd._recommend_plan(user)
        assert rec == "PROFESIONAL"


@pytest.mark.django_db
class TestSemillaLimits:
    def test_semilla_max_5_users(self):
        tenant, admin = _make_tenant_and_admin(plan="semilla")
        client = _auth_client(admin)
        for i in range(1, 5):
            User.objects.create_user(
                email=f"semilla{i}@farm.com",
                password="Pass1234!",
                tenant=tenant,
                role=User.Role.OPERATOR,
                is_active=True,
            )
        assert User.objects.filter(tenant=tenant).count() == 5
        resp = client.post(
            USERS_URL,
            {
                "full_name": "Sixth User",
                "email": "sixth@semilla.com",
                "role": "operator",
            },
        )
        assert resp.status_code == 400
        assert "5 usuarios" in resp.data["detail"]
        assert resp.data["current_count"] == 5
        assert resp.data["limit"] == 5
        assert resp.data["plan"] == "SEMILLA"
        assert "upgrade_url" in resp.data

    def test_semilla_only_admin_operario_allowed(self):
        tenant, admin = _make_tenant_and_admin(plan="semilla")
        client = _auth_client(admin)
        resp_ok = client.post(
            USERS_URL,
            {
                "full_name": "Op User",
                "email": "op@semilla.com",
                "role": "operator",
            },
        )
        assert resp_ok.status_code == 201
        resp_bad = client.post(
            USERS_URL,
            {
                "full_name": "RO User",
                "email": "ro@semilla.com",
                "role": "readonly",
            },
        )
        assert resp_bad.status_code == 400
        assert "Solo roles Admin y Operario" in str(resp_bad.data)

    def test_trial_same_limits(self):
        tenant, admin = _make_tenant_and_admin()
        client = _auth_client(admin)
        resp_role = client.post(
            USERS_URL,
            {
                "full_name": "RO User",
                "email": "ro@trial.com",
                "role": "readonly",
            },
        )
        assert resp_role.status_code == 400
        assert "Solo roles Admin y Operario" in str(resp_role.data)
        for i in range(1, 5):
            User.objects.create_user(
                email=f"trial{i}@farm.com",
                password="Pass1234!",
                tenant=tenant,
                role=User.Role.OPERATOR,
                is_active=True,
            )
        resp_limit = client.post(
            USERS_URL,
            {
                "full_name": "Sixth User",
                "email": "sixth@trial.com",
                "role": "operator",
            },
        )
        assert resp_limit.status_code == 400
        # Un trial vive en `Tenant.plan == "semilla"`: no hay un plan "trial"
        # aparte, así que el límite reporta el plan real.
        assert resp_limit.data["plan"] == "SEMILLA"
