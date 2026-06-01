from django.contrib import admin
from django.db.models import Count, Max

from .models import ReferralCode, Tenant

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


@admin.register(ReferralCode)
class ReferralCodeAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "usage_count", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("code", "name")
    readonly_fields = ("created_at", "usage_count")
    ordering = ("-created_at",)
    actions = ["activate_codes", "deactivate_codes"]

    @admin.display(description="Usos")
    def usage_count(self, obj):
        return Tenant.objects.filter(referral_code=obj.code).count()

    @admin.action(description="Activar códigos seleccionados")
    def activate_codes(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f"{updated} código(s) activado(s).")

    @admin.action(description="Desactivar códigos seleccionados")
    def deactivate_codes(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f"{updated} código(s) desactivado(s).")
