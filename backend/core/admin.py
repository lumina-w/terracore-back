from django import forms
from django.contrib import admin, messages
from django.db.models import Count, Max, Sum

from billing.wompi_service import CUSTOM_PRICED_PLANS
from core.models import AuditEvent, ReferralCode, Tenant


class TenantAdminForm(forms.ModelForm):
    class Meta:
        model = Tenant
        # ModelAdmin builds the full form from its own fields; this one only adds the rule.
        fields = ("plan", "custom_price_cents")

    def clean_plan(self):
        """Not even by hand: a plan outside `SELLABLE_PLANS` is not opened from here
        either. A tenant already on it can keep it."""
        from billing.services import plan_is_sellable

        plan = self.cleaned_data["plan"]
        previous = self.instance.plan if self.instance.pk else None
        if plan != previous and not plan_is_sellable(plan):
            raise forms.ValidationError(
                "Este plan todavía no está habilitado (SELLABLE_PLANS). Solo se activa Semilla."
            )
        return plan

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("custom_price_cents") and cleaned.get("plan") not in CUSTOM_PRICED_PLANS:
            self.add_error(
                "custom_price_cents",
                "Solo un plan con precio a la medida (Enterprise) lleva precio acordado.",
            )
        return cleaned


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    form = TenantAdminForm
    list_display = (
        "name",
        "plan",
        "billing_status",
        "referral_code",
        "active",
        "cancellation_effective_at",
        "created_at",
        "user_count",
        "last_activity",
        "estimated_mrr",
    )
    list_filter = (
        "plan",
        "billing_status",
        "referral_code",
        "active",
        ("created_at", admin.DateFieldListFilter),
    )
    search_fields = ("name", "referral_code", "users__email")
    # cancellation_requested_at is an audit stamp: the action below writes it,
    # nobody edits it by hand. cancellation_effective_at stays editable so the
    # notice window can be adjusted for a specific customer.
    readonly_fields = ("id", "created_at", "cancellation_requested_at")
    ordering = ("-created_at",)
    actions = ["schedule_cancellation", "erase_customer_data"]

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(
                _user_count=Count("users"),
                _last_activity=Max("users__last_login"),
            )
        )

    @admin.display(description="Usuarios", ordering="_user_count")
    def user_count(self, obj):
        return obj._user_count

    @admin.display(description="Última actividad", ordering="_last_activity")
    def last_activity(self, obj):
        return obj._last_activity or "—"

    @admin.display(description="MRR")
    def estimated_mrr(self, obj):
        # Imported here: commercial depends on core, as billing does (see below).
        from commercial.metrics import monthly_recurring_revenue

        return f"${monthly_recurring_revenue(obj):,} COP"

    @admin.action(description="Borrar los datos del cliente (conserva sus pagos)")
    def erase_customer_data(self, request, queryset):
        # Imported here for the same reason as billing below.
        from commercial.services.erasure import erase_tenant

        count = 0
        for tenant in queryset:
            erase_tenant(tenant)
            count += 1
        self.message_user(request, f"Datos borrados de {count} cliente(s).", messages.SUCCESS)

    @admin.action(description="Cancelar suscripción con 30 días de aviso")
    def schedule_cancellation(self, request, queryset):
        # Imported here on purpose: billing depends on core, so a module-level
        # import would invert that direction for the whole admin module.
        from billing import services

        scheduled, already_scheduled, already_cancelled = 0, 0, 0
        for tenant in queryset:
            if tenant.billing_status == "cancelled":
                already_cancelled += 1
            elif tenant.has_scheduled_cancellation:
                already_scheduled += 1
            else:
                services.schedule_cancellation(tenant)
                scheduled += 1

        parts = []
        if scheduled:
            parts.append(
                f"{scheduled} suscripción(es) programada(s) para cancelarse en "
                f"{services.CANCELLATION_NOTICE_DAYS} días."
            )
        if already_scheduled:
            parts.append(f"{already_scheduled} ya tenía(n) cancelación programada.")
        if already_cancelled:
            parts.append(f"{already_cancelled} ya estaba(n) cancelada(s).")

        self.message_user(
            request,
            " ".join(parts),
            level=messages.SUCCESS if scheduled else messages.WARNING,
        )


@admin.register(ReferralCode)
class ReferralCodeAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "name",
        "usage_count",
        "approved_payments",
        "is_active",
        "created_at",
    )
    list_filter = ("is_active",)
    search_fields = ("code", "name")
    readonly_fields = ("created_at", "usage_count", "approved_payments")
    ordering = ("-created_at",)
    actions = ["activate_codes", "deactivate_codes"]

    @admin.display(description="Clientes")
    def usage_count(self, obj):
        return Tenant.objects.filter(referral_code=obj.code).count()

    @admin.display(description="Pagos aprobados")
    def approved_payments(self, obj):
        from billing.models import Payment

        totals = Payment.objects.filter(
            referral_code=obj.code, status=Payment.Status.APPROVED
        ).aggregate(count=Count("id"), cents=Sum("amount_in_cents"))
        cop = (totals["cents"] or 0) // 100
        return f"{totals['count']} pago(s), ${cop:,.0f} COP"

    @admin.action(description="Activar códigos seleccionados")
    def activate_codes(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f"{updated} código(s) activado(s).")

    @admin.action(description="Desactivar códigos seleccionados")
    def deactivate_codes(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f"{updated} código(s) desactivado(s).")


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "action",
        "model_name",
        "object_id",
        "user_email",
        "ip_address",
        "tenant",
    )
    list_filter = ("action", "model_name")
    search_fields = ("user_email", "object_id")
    readonly_fields = [f.name for f in AuditEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
