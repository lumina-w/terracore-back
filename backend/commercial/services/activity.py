"""Daily activity snapshot and retention of the commercial tables.

A person is active on a day when the audit trail (`core.AuditEvent`) holds an
action of theirs: a sign-in or any write TerraCore audits. Failed sign-ins do
not count. No user id leaves this module, only counts.
"""

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from accounts.models import User
from commercial.models import ActivityDaily, CommercialEvent, CommercialTombstone, InternalAccessLog
from core.models import AuditEvent

EVENT_RETENTION_DAYS = 180
TOMBSTONE_RETENTION_DAYS = 730
ACTIVITY_RETENTION_DAYS = 760
ACCESS_LOG_RETENTION_DAYS = 365
NOT_ACTIVITY = ("LOGIN_FAILED",)


def reporting_today(now: datetime | None = None) -> date:
    now = now or timezone.now()
    return now.astimezone(ZoneInfo(settings.COMMERCIAL_REPORTING_TIMEZONE)).date()


def _start(day: date) -> datetime:
    return datetime.combine(
        day, datetime.min.time(), tzinfo=ZoneInfo(settings.COMMERCIAL_REPORTING_TIMEZONE)
    )


def activity_counts(day: date) -> dict[str, Any]:
    end = _start(day + timedelta(days=1))
    people = User.objects.filter(tenant__isnull=False, is_staff=False)
    actions = AuditEvent.objects.filter(user__isnull=False, user__is_staff=False).exclude(
        action__in=NOT_ACTIVITY
    )

    def active(days: int, field: str = "user_id") -> int:
        window = actions.filter(created_at__gte=end - timedelta(days=days), created_at__lt=end)
        return window.values(field).distinct().count()

    return {
        "registered_users": people.filter(is_active=True, created_at__lt=end).count(),
        "new_users": people.filter(created_at__gte=_start(day), created_at__lt=end).count(),
        "active_users_1d": active(1),
        "active_users_7d": active(7),
        "active_users_30d": active(30),
        "active_accounts_30d": active(30, "tenant_id"),
        "features": [],
    }


def snapshot_day(day: date | None = None) -> ActivityDaily:
    """Upsert the counts of `day` (default: yesterday in the reporting timezone)."""
    day = day or reporting_today() - timedelta(days=1)
    row, _ = ActivityDaily.objects.update_or_create(
        date=day, defaults={**activity_counts(day), "computed_at": timezone.now()}
    )
    return row


def prune(now: datetime | None = None) -> dict[str, Any]:
    now = now or timezone.now()
    events, _ = CommercialEvent.objects.filter(
        created_at__lt=now - timedelta(days=EVENT_RETENTION_DAYS)
    ).delete()
    tombstones, _ = CommercialTombstone.objects.filter(
        erased_at__lt=now - timedelta(days=TOMBSTONE_RETENTION_DAYS)
    ).delete()
    activity, _ = ActivityDaily.objects.filter(
        date__lt=reporting_today(now) - timedelta(days=ACTIVITY_RETENTION_DAYS)
    ).delete()
    access_log, _ = InternalAccessLog.objects.filter(
        created_at__lt=now - timedelta(days=ACCESS_LOG_RETENTION_DAYS)
    ).delete()
    return {
        "events": events,
        "tombstones": tombstones,
        "activity": activity,
        "access_log": access_log,
    }
