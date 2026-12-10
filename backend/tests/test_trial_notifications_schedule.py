"""Los avisos de prueba corren a diario desde Celery Beat.

`check_trial_notifications` (avisos a 10 y 5 días, y el de prueba vencida) es
un comando de gestión que decía "Run daily via cron", pero ningún cron ni
schedule lo corría: nadie recibía esos avisos. Ahora lo envuelve la tarea
`billing.tasks.check_trial_notifications`, programada en `CELERY_BEAT_SCHEDULE`.

Al ponerlo a correr, el comando solo avisa a los usuarios de un tenant que
sigue en `trial`, y la fecha de fin es la del tenant (`Tenant.trial_ends_at`):
un tenant que ya paga o canjeó una licencia no debe leer "tu trial ha
expirado, adquiere un plan".
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

from accounts.models import User
from billing import tasks
from core.models import Tenant
from notifications.models import Notification

TASK_NAME = "billing.tasks.check_trial_notifications"


def _admin(billing_status, days_left, email):
    now = timezone.now()
    tenant = Tenant.objects.create(
        name="Finca Avisos",
        billing_status=billing_status,
        trial_ends_at=now + timedelta(days=days_left),
    )
    user = User.objects.create_user(
        email=email,
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        trial_status=User.TrialStatus.ACTIVE,
        trial_start_date=now,
        trial_end_date=now + timedelta(days=days_left),
    )
    return tenant, user


class TestTheTaskIsScheduled:
    def test_it_is_in_the_beat_schedule(self):
        scheduled = {entry["task"] for entry in settings.CELERY_BEAT_SCHEDULE.values()}
        assert TASK_NAME in scheduled

    def test_it_is_registered_with_the_celery_app(self):
        from config.celery import app

        assert TASK_NAME in app.tasks

    def test_it_runs_the_management_command(self):
        with patch.object(tasks, "call_command") as command:
            assert tasks.check_trial_notifications() == {"status": "ok"}

        command.assert_called_once_with("check_trial_notifications")


@pytest.mark.django_db
class TestTheScheduledRun:
    def test_it_notifies_a_tenant_still_in_trial(self):
        _, user = _admin("trial", 10, "trial@avisos.example.com")

        tasks.check_trial_notifications()

        assert Notification.objects.filter(
            recipient=user, type=Notification.Type.TRIAL_10_DAYS
        ).exists()


@pytest.mark.django_db
class TestOnlyTenantsStillInTrialAreNotified:
    def test_a_licensed_or_paying_tenant_gets_no_countdown(self):
        _, user = _admin("active", 10, "paga@avisos.example.com")

        call_command("check_trial_notifications")

        assert not Notification.objects.filter(recipient=user).exists()

    def test_a_licensed_or_paying_tenant_is_not_told_its_trial_expired(self):
        _, user = _admin("active", -1, "pagado@avisos.example.com")

        call_command("check_trial_notifications")

        assert not Notification.objects.filter(recipient=user).exists()
        user.refresh_from_db()
        assert user.trial_status == User.TrialStatus.ACTIVE

    def test_a_tenant_in_trial_is_still_told_its_trial_expired(self):
        _, user = _admin("trial", -1, "vencido@avisos.example.com")

        call_command("check_trial_notifications")

        assert Notification.objects.filter(
            recipient=user, type=Notification.Type.TRIAL_EXPIRED
        ).exists()
        user.refresh_from_db()
        assert user.trial_status == User.TrialStatus.EXPIRED
