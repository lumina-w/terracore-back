from django.contrib import admin
from django.db.models import Count, Max

from .models import Tenant

_MRR = {
    "semilla": 10_000_000,
    "profesional": 18_000_000,
    "enterprise": 30_000_000,
}


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("name", "plan", "billing_status", "referral_code", "active", "created_at", "user_count", "last_activity", "estimated_mrr")
    list_filter = ("plan", "billing_status", "referral_code", "active", ("created_at", admin.DateFieldListFilter))
    search_fields = ("name", "referral_code", "users__email")
    readonly_fields = ("id", "created_at")
    ordering = ("-created_at",)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _user_count=Count("users"),
            _last_activity=Max("users__last_login"),
        )

    @admin.display(description="Usuarios", ordering="_user_count")
    def user_count(self, obj):
        return obj._user_count

    @admin.display(description="Última actividad", ordering="_last_activity")
    def last_activity(self, obj):
        return obj._last_activity or "—"

    @admin.display(description="MRR estimado")
    def estimated_mrr(self, obj):
        return f"${_MRR.get(obj.plan, 0):,} COP"
