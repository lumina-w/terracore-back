"""Facts the internal commercial API serves to Lúmina OS (LW-STD-IPI, contract v1).

No model here has a foreign key to `Tenant` or `User`: the rows outlive the
accounts they describe and never hold personal or farm data.
"""

import uuid

from django.db import models


class CommercialEventType(models.TextChoices):
    ACCOUNT_CREATED = "account.created", "account.created"
    ACCOUNT_UPDATED = "account.updated", "account.updated"
    ACCOUNT_DELETED = "account.deleted", "account.deleted"
    ACCOUNT_ERASED = "account.erased", "account.erased"
    SUBSCRIPTION_CREATED = "subscription.created", "subscription.created"
    SUBSCRIPTION_TRIAL_STARTED = "subscription.trial_started", "subscription.trial_started"
    SUBSCRIPTION_TRIAL_ENDED = "subscription.trial_ended", "subscription.trial_ended"
    SUBSCRIPTION_ACTIVATED = "subscription.activated", "subscription.activated"
    SUBSCRIPTION_PLAN_CHANGED = "subscription.plan_changed", "subscription.plan_changed"
    SUBSCRIPTION_PAST_DUE = "subscription.past_due", "subscription.past_due"
    SUBSCRIPTION_CANCELLATION_SCHEDULED = (
        "subscription.cancellation_scheduled",
        "subscription.cancellation_scheduled",
    )
    SUBSCRIPTION_CANCELED = "subscription.canceled", "subscription.canceled"
    SUBSCRIPTION_EXPIRED = "subscription.expired", "subscription.expired"
    SUBSCRIPTION_REACTIVATED = "subscription.reactivated", "subscription.reactivated"
    PAYMENT_SUCCEEDED = "payment.succeeded", "payment.succeeded"
    PAYMENT_FAILED = "payment.failed", "payment.failed"
    PAYMENT_REFUNDED = "payment.refunded", "payment.refunded"


class CommercialEvent(models.Model):
    """Append-only outbox. `sequence` is gap-free in commit order (IPI-DATA-04a)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sequence = models.BigIntegerField(unique=True, editable=False)
    type = models.CharField(max_length=40, choices=CommercialEventType.choices)
    account_id = models.UUIDField(db_index=True)
    subject_id = models.CharField(max_length=64, blank=True, default="")
    occurred_at = models.DateTimeField()
    data = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "commercial_events"
        ordering = ["sequence"]

    def __str__(self) -> str:
        return f"{self.sequence} {self.type}"


class CommercialTombstone(models.Model):
    """What remains of a deleted tenant: its random id and the erasure time."""

    account_id = models.UUIDField(primary_key=True)
    account_created_at = models.DateTimeField(null=True, blank=True)
    erased_at = models.DateTimeField(db_index=True)

    class Meta:
        db_table = "commercial_tombstones"

    def __str__(self) -> str:
        return str(self.account_id)


class ActivityDaily(models.Model):
    """Counts of one day cut at the reporting timezone. No user id is stored."""

    date = models.DateField(primary_key=True)
    registered_users = models.PositiveIntegerField()
    new_users = models.PositiveIntegerField()
    active_users_1d = models.PositiveIntegerField()
    active_users_7d = models.PositiveIntegerField()
    active_users_30d = models.PositiveIntegerField()
    active_accounts_30d = models.PositiveIntegerField()
    features = models.JSONField(default=list)
    computed_at = models.DateTimeField()

    class Meta:
        db_table = "commercial_activity_daily"
        ordering = ["date"]

    def __str__(self) -> str:
        return self.date.isoformat()


class InternalAccessLog(models.Model):
    """One row per request to the internal API. Never stores a token."""

    kid = models.CharField(max_length=64, blank=True)
    jti_hash = models.CharField(max_length=64, blank=True)
    scope = models.CharField(max_length=64, blank=True)
    path = models.CharField(max_length=200)
    status = models.PositiveSmallIntegerField()
    record_count = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(default=0)
    request_id = models.UUIDField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "commercial_internal_access_log"

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M:%S} {self.path} {self.status}"
