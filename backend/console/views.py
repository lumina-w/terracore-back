from django.db.models import Count
from django.views.generic import DetailView, ListView

from billing.models import Payment
from commercial.metrics import monthly_recurring_revenue, total_monthly_recurring_revenue
from console.access import OpsConsoleRequiredMixin
from core.models import Tenant

BILLING_STATUS_ORDER = ["active", "trial", "past_due", "cancelled"]


class TenantListView(OpsConsoleRequiredMixin, ListView):
    model = Tenant
    template_name = "console/tenant_list.html"
    context_object_name = "tenants"
    paginate_by = 50

    def get_queryset(self):
        return Tenant.objects.annotate(
            user_count=Count("users", distinct=True),
            facility_count=Count("facilities", distinct=True),
        ).order_by("-created_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        status_rows = Tenant.objects.values("billing_status").annotate(n=Count("id"))
        status_counts = {status: 0 for status in BILLING_STATUS_ORDER}
        for row in status_rows:
            status_counts[row["billing_status"]] = row["n"]

        paying = Tenant.objects.filter(billing_status__in=("active", "past_due"))
        mrr_total = total_monthly_recurring_revenue(paying.prefetch_related("licenses"))

        context["status_summary"] = [
            {"status": status, "count": status_counts.get(status, 0)}
            for status in BILLING_STATUS_ORDER
        ]
        context["total_tenants"] = sum(status_counts.values())
        context["mrr_total"] = mrr_total
        return context


class TenantDetailView(OpsConsoleRequiredMixin, DetailView):
    model = Tenant
    template_name = "console/tenant_detail.html"
    context_object_name = "tenant"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tenant = self.object

        context["users"] = tenant.users.all().order_by("email")
        context["facilities"] = tenant.facilities.all().order_by("name")

        payments = Payment.objects.filter(tenant=tenant).order_by("-created_at")
        context["payments"] = [
            {"payment": payment, "amount_cop": payment.amount_in_cents / 100}
            for payment in payments
        ]

        context["estimated_mrr"] = monthly_recurring_revenue(tenant)

        # No existe ningun modelo de metering/uso en el repo: se muestra
        # explicitamente, nunca un numero inventado.
        context["usage_available"] = False
        context["usage_message"] = "No disponible: no existe modelo de uso todavía"
        return context
