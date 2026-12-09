"""TerraCore facts in the shapes of the internal commercial contract (v1).

A tenant is an `organization` account with one subscription. Only allowlisted
fields leave: never the tenant name, NIT, users, emails or farm data.
"""

from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from django.conf import settings

from billing.models import Payment
from billing.services import PAID_PERIOD_DAYS
from billing.wompi_service import (
    CURRENCY,
    CUSTOM_PRICED_PLANS,
    PLAN_AMOUNTS_CENTS,
    tenant_amount_cents,
)
from core.models import Tenant

ACTIVE = "active"
SUSPENDED = "suspended"
DELETED = "deleted"

SUBSCRIPTION_STATUS = {
    "trial": "trialing",
    "active": "active",
    "past_due": "past_due",
    "cancelled": "canceled",
}
PAYMENT_STATUS = {
    Payment.Status.PENDING: "pending",
    Payment.Status.APPROVED: "succeeded",
    Payment.Status.DECLINED: "failed",
    Payment.Status.ERROR: "failed",
}
FAILURE_CODE = {
    Payment.Status.DECLINED: "card_declined",
    Payment.Status.ERROR: "processing_error",
}
# DR-14: Enterprise is sold at a negotiated price per customer.


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


def day_start(value: date | str | None) -> str | None:
    """A local calendar day as the instant it starts in the reporting timezone, in UTC.

    A model saved with a date given as text still holds that text when its
    `post_save` builds the event snapshot, hence the `str`.
    """
    if value is None:
        return None
    if isinstance(value, str):
        value = date.fromisoformat(value[:10])
    local = datetime.combine(
        value, time.min, tzinfo=ZoneInfo(settings.COMMERCIAL_REPORTING_TIMEZONE)
    )
    return iso(local.astimezone(ZoneInfo("UTC")))


def money(amount_minor: int) -> dict[str, Any]:
    return {"amount_minor": amount_minor, "currency": CURRENCY}


def subscription_id(tenant_id: Any) -> str:
    return f"sub_{tenant_id}"


def account_status(tenant: Tenant) -> str:
    return ACTIVE if tenant.active else SUSPENDED


def subscription_status(tenant: Tenant) -> str:
    return SUBSCRIPTION_STATUS.get(tenant.billing_status, "expired")


def plan_snapshot(code: str) -> dict[str, Any]:
    return {
        "code": code,
        "name": Tenant.Plan(code).label,
        "is_paid": True,
        "active": code in settings.SELLABLE_PLANS,
        "billing_interval": "day",
        "interval_count": PAID_PERIOD_DAYS,
        "prices": [money(PLAN_AMOUNTS_CENTS[code])],
        "custom_pricing": code in CUSTOM_PRICED_PLANS,
    }


def plans() -> list[dict[str, Any]]:
    return [plan_snapshot(code) for code in Tenant.Plan.values]


def account_snapshot(tenant: Tenant) -> dict[str, Any]:
    return {
        "id": str(tenant.pk),
        "account_type": "organization",
        "status": account_status(tenant),
        "created_at": iso(tenant.created_at),
        "updated_at": iso(tenant.updated_at),
        "deleted_at": None,
        "erased": False,
        "country": "CO",
        "members_count": tenant.users.filter(is_active=True).count(),
        "current_plan_code": tenant.plan,
        "current_subscription_status": subscription_status(tenant),
        "acquisition": None,
        "contact": None,
        "display_name": None,
    }


def _licensed(tenant: Tenant) -> bool:
    return tenant.licenses.exists()


def subscription_snapshot(tenant: Tenant) -> dict[str, Any]:
    status = subscription_status(tenant)
    licensed = _licensed(tenant)
    if licensed:
        source = "license"
    elif status == "trialing":
        source = "none"
    else:
        source = "provider"
    last_paid = (
        tenant.payments.filter(status=Payment.Status.APPROVED).order_by("-period_end").first()
    )
    charged = status in ("active", "past_due") and source == "provider"
    canceled = status == "canceled"
    return {
        "id": subscription_id(tenant.pk),
        "account_id": str(tenant.pk),
        "plan_code": tenant.plan,
        "status": status,
        "billing_source": source,
        "cancel_at_period_end": tenant.cancellation_effective_at is not None and not canceled,
        "trial_start": iso(tenant.created_at) if tenant.trial_ends_at else None,
        "trial_end": iso(tenant.trial_ends_at),
        "current_period_start": day_start(last_paid.period_start) if last_paid else None,
        "current_period_end": day_start(last_paid.period_end) if last_paid else None,
        "started_at": iso(tenant.created_at),
        "canceled_at": iso(tenant.cancellation_requested_at),
        "ended_at": (
            (day_start(tenant.cancellation_effective_at) or iso(tenant.updated_at))
            if canceled
            else None
        ),
        "price": money(tenant_amount_cents(tenant)) if charged else None,
        "billing_interval": "day" if charged else None,
        "interval_count": PAID_PERIOD_DAYS if charged else None,
        "updated_at": iso(tenant.updated_at),
    }


def payment_snapshot(payment: Payment) -> dict[str, Any]:
    approved = payment.status == Payment.Status.APPROVED
    return {
        "id": str(payment.pk),
        "account_id": str(payment.tenant_id),
        "subscription_id": subscription_id(payment.tenant_id),
        "status": PAYMENT_STATUS[payment.status],
        "amount_minor": max(payment.amount_in_cents, 0),
        "currency": payment.currency,
        "refunded_amount_minor": 0,
        "provider": "wompi",
        "paid_at": iso(payment.updated_at) if approved else None,
        "period_start": day_start(payment.period_start),
        "period_end": day_start(payment.period_end),
        "failure_code": FAILURE_CODE.get(payment.status),
        "created_at": iso(payment.created_at),
        "updated_at": iso(payment.updated_at),
    }
