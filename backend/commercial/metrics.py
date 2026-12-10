"""Commercial indicators as `commercial-model.md` (LW-STD-IPI) defines them."""

from decimal import ROUND_HALF_UP, Decimal

from commercial.snapshots import subscription_snapshot
from core.models import Tenant

MONTHS_PER_INTERVAL = {
    "day": Decimal(12) / Decimal(365),
    "month": Decimal(1),
    "year": Decimal(12),
}


def monthly_recurring_revenue(tenant: Tenant) -> Decimal:
    """MRR of one tenant in COP (whole pesos).

    Only a subscription the provider charges in `active` or `past_due` counts, at
    its own price normalized to a month. Trials, licenses and cancelled tenants are
    zero, and a negotiated Enterprise price counts as agreed, never the list price.
    """
    subscription = subscription_snapshot(tenant)
    price = subscription["price"]
    if price is None:
        return Decimal(0)
    months = subscription["interval_count"] * MONTHS_PER_INTERVAL[subscription["billing_interval"]]
    pesos = Decimal(price["amount_minor"]) / 100 / months
    return pesos.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def total_monthly_recurring_revenue(tenants) -> Decimal:
    return sum((monthly_recurring_revenue(t) for t in tenants), Decimal(0))
