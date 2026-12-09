"""Commercial events from `Tenant` and `Payment` saves and deletes.

Receivers of Django model signals, so `core` and `billing` never import this
app. Each event commits or rolls back with the change it describes. A change
made with `QuerySet.update()` emits no signal and therefore no event: billing
code changes tenants and payments with `save()`.
"""

from typing import Any

from django.utils import timezone

from billing.models import Payment
from billing.wompi_service import tenant_amount_cents
from commercial.models import CommercialEventType as Event
from commercial.services.outbox import record_erasure, record_event
from commercial.snapshots import (
    SUBSCRIPTION_STATUS,
    account_snapshot,
    money,
    payment_snapshot,
    subscription_snapshot,
)
from core.models import Tenant

TENANT_FIELDS = (
    "active",
    "plan",
    "custom_price_cents",
    "billing_status",
    "cancellation_effective_at",
)
_PREVIOUS = "_commercial_previous"


def _touches(update_fields: Any, fields: tuple[str, ...]) -> bool:
    return update_fields is None or bool(set(fields) & set(update_fields))


def remember_tenant(
    sender: Any, instance: Tenant, raw: bool = False, update_fields: Any = None, **_: Any
) -> None:
    if raw or instance._state.adding or not _touches(update_fields, TENANT_FIELDS):
        return
    previous = Tenant.objects.filter(pk=instance.pk).values(*TENANT_FIELDS).first()
    if previous is not None:
        setattr(instance, _PREVIOUS, previous)


def _billing_events(old: str, new: str) -> list[str]:
    if new == "active":
        if old == "trial":
            return [Event.SUBSCRIPTION_TRIAL_ENDED, Event.SUBSCRIPTION_ACTIVATED]
        if old == "cancelled":
            return [Event.SUBSCRIPTION_REACTIVATED]
        return [Event.SUBSCRIPTION_ACTIVATED]
    if new == "past_due":
        events = [Event.SUBSCRIPTION_TRIAL_ENDED] if old == "trial" else []
        return [*events, Event.SUBSCRIPTION_PAST_DUE]
    if new == "cancelled":
        if old == "trial":
            return [Event.SUBSCRIPTION_TRIAL_ENDED, Event.SUBSCRIPTION_EXPIRED]
        return [Event.SUBSCRIPTION_CANCELED]
    if new == "trial":
        return [Event.SUBSCRIPTION_TRIAL_STARTED]
    return []


def on_tenant_saved(
    sender: Any,
    instance: Tenant,
    created: bool,
    raw: bool = False,
    update_fields: Any = None,
    **_: Any,
) -> None:
    if raw:
        return
    now = timezone.now()
    account_id = instance.pk
    sub_id = f"sub_{instance.pk}"
    if created:
        record_event(Event.ACCOUNT_CREATED, account_id, account_snapshot(instance), now)
        subscription = subscription_snapshot(instance)
        record_event(Event.SUBSCRIPTION_CREATED, account_id, subscription, now, sub_id)
        if instance.billing_status == "trial":
            record_event(Event.SUBSCRIPTION_TRIAL_STARTED, account_id, subscription, now, sub_id)
        return
    previous = instance.__dict__.pop(_PREVIOUS, None)
    if previous is None:
        return
    changed = {field for field in TENANT_FIELDS if previous[field] != getattr(instance, field)}
    if not changed:
        return
    if update_fields is not None and "updated_at" not in update_fields:
        # `auto_now` only moves when the field is saved; keep the paging key honest.
        instance.updated_at = now
        Tenant.objects.filter(pk=instance.pk).update(updated_at=now)
    if "active" in changed:
        account = account_snapshot(instance)
        account["previous"] = {"status": "active" if previous["active"] else "suspended"}
        record_event(Event.ACCOUNT_UPDATED, account_id, account, now)
    subscription = subscription_snapshot(instance)
    if "plan" in changed or "custom_price_cents" in changed:
        old = Tenant(plan=previous["plan"], custom_price_cents=previous["custom_price_cents"])
        prior = {"plan_code": previous["plan"]} if "plan" in changed else {}
        if subscription["price"] is not None:
            prior["price"] = money(tenant_amount_cents(old))
        data = {**subscription, "previous": prior}
        record_event(Event.SUBSCRIPTION_PLAN_CHANGED, account_id, data, now, sub_id)
    if "billing_status" in changed:
        old = previous["billing_status"]
        status_previous = {"status": SUBSCRIPTION_STATUS.get(old, "expired")}
        for event in _billing_events(old, instance.billing_status):
            data = {**subscription, "previous": status_previous}
            record_event(event, account_id, data, now, sub_id)
    if (
        "cancellation_effective_at" in changed
        and instance.cancellation_effective_at is not None
        and instance.billing_status != "cancelled"
    ):
        record_event(
            Event.SUBSCRIPTION_CANCELLATION_SCHEDULED, account_id, subscription, now, sub_id
        )


def on_tenant_deleted(sender: Any, instance: Tenant, **_: Any) -> None:
    record_erasure(instance.pk, account_created_at=instance.created_at)


def remember_payment(
    sender: Any, instance: Payment, raw: bool = False, update_fields: Any = None, **_: Any
) -> None:
    if raw or instance._state.adding or not _touches(update_fields, ("status",)):
        return
    status = Payment.objects.filter(pk=instance.pk).values_list("status", flat=True).first()
    setattr(instance, _PREVIOUS, status)


PAYMENT_EVENT = {
    Payment.Status.APPROVED: Event.PAYMENT_SUCCEEDED,
    Payment.Status.DECLINED: Event.PAYMENT_FAILED,
    Payment.Status.ERROR: Event.PAYMENT_FAILED,
}


def on_payment_saved(
    sender: Any, instance: Payment, created: bool, raw: bool = False, **_: Any
) -> None:
    if raw:
        return
    previous = None if created else instance.__dict__.pop(_PREVIOUS, None)
    if not created and (previous is None or previous == instance.status):
        return
    event = PAYMENT_EVENT.get(instance.status)
    if event is None:
        return
    data = payment_snapshot(instance)
    record_event(event, instance.tenant_id, data, timezone.now(), str(instance.pk))
