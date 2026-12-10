"""MRR in the console and the admin, as `commercial-model.md` defines it."""

from decimal import Decimal

import pytest
from django.utils import timezone

from billing.models import LicenseCode
from billing.wompi_service import PLAN_AMOUNTS_CENTS, tenant_amount_cents
from commercial.metrics import monthly_recurring_revenue, total_monthly_recurring_revenue
from commercial.models import CommercialEvent
from core.admin import TenantAdminForm
from core.models import Tenant


def _monthly(cents: int) -> Decimal:
    # A 30-day period normalized to a month: price / (30 x 12/365).
    return (Decimal(cents) / 100 * 365 / 360).quantize(Decimal(1))


@pytest.mark.django_db
class TestMonthlyRecurringRevenue:
    def test_paying_tenant_counts_its_price_per_month(self):
        tenant = Tenant.objects.create(name="A", plan="semilla", billing_status="active")
        assert monthly_recurring_revenue(tenant) == _monthly(PLAN_AMOUNTS_CENTS["semilla"])

    def test_past_due_still_counts(self):
        tenant = Tenant.objects.create(name="A", plan="semilla", billing_status="past_due")
        assert monthly_recurring_revenue(tenant) > 0

    @pytest.mark.parametrize("status", ["trial", "cancelled"])
    def test_trials_and_cancelled_tenants_are_zero(self, status):
        tenant = Tenant.objects.create(name="A", plan="semilla", billing_status=status)
        assert monthly_recurring_revenue(tenant) == 0

    def test_licensed_tenant_is_zero(self):
        tenant = Tenant.objects.create(name="A", plan="semilla", billing_status="active")
        LicenseCode.objects.create(
            code="LIC-MRR-1", plan="semilla", is_used=True, used_by=tenant, used_at=timezone.now()
        )
        assert monthly_recurring_revenue(tenant) == 0

    def test_enterprise_counts_the_agreed_price(self):
        tenant = Tenant.objects.create(
            name="E", plan="enterprise", billing_status="active", custom_price_cents=3_600_000_00
        )
        assert tenant_amount_cents(tenant) == 3_600_000_00
        assert monthly_recurring_revenue(tenant) == _monthly(3_600_000_00)

    def test_enterprise_without_agreed_price_counts_the_list_price_it_is_charged(self):
        tenant = Tenant.objects.create(name="E", plan="enterprise", billing_status="active")
        assert tenant_amount_cents(tenant) == PLAN_AMOUNTS_CENTS["enterprise"]

    def test_total_sums_tenants(self):
        a = Tenant.objects.create(name="A", plan="semilla", billing_status="active")
        b = Tenant.objects.create(name="B", plan="profesional", billing_status="active")
        Tenant.objects.create(name="C", plan="semilla")
        assert total_monthly_recurring_revenue(Tenant.objects.all()) == (
            monthly_recurring_revenue(a) + monthly_recurring_revenue(b)
        )


@pytest.mark.django_db
def test_agreed_price_is_only_for_custom_priced_plans():
    tenant = Tenant.objects.create(name="A", plan="semilla")
    form = TenantAdminForm(data={"plan": "semilla", "custom_price_cents": 100}, instance=tenant)
    assert not form.is_valid()
    assert "custom_price_cents" in form.errors


@pytest.mark.django_db
def test_new_agreed_price_is_a_subscription_price_change_event():
    tenant = Tenant.objects.create(
        name="E", plan="enterprise", billing_status="active", custom_price_cents=3_000_000_00
    )
    tenant.custom_price_cents = 4_000_000_00
    tenant.save(update_fields=["custom_price_cents"])
    event = CommercialEvent.objects.filter(type="subscription.plan_changed").latest("sequence")
    assert event.data["price"]["amount_minor"] == 4_000_000_00
    assert event.data["previous"] == {"price": {"amount_minor": 3_000_000_00, "currency": "COP"}}
