from django.contrib import admin

from billing.models import LicenseCode, Payment, WompiEvent


@admin.register(LicenseCode)
class LicenseCodeAdmin(admin.ModelAdmin):
    list_display = ["code", "plan", "is_used", "used_by", "created_at", "used_at"]
    list_filter = ["plan", "is_used"]
    search_fields = ["code", "used_by__name"]
    readonly_fields = ["id", "created_at", "used_at", "used_by"]
    actions = ["generate_semilla", "generate_profesional", "generate_enterprise"]

    def generate_semilla(self, request, queryset):
        for _ in range(5):
            LicenseCode.generate("semilla")
        self.message_user(request, "5 códigos Semilla generados.")

    generate_semilla.short_description = "Generar 5 códigos Semilla"

    def generate_profesional(self, request, queryset):
        for _ in range(5):
            LicenseCode.generate("profesional")
        self.message_user(request, "5 códigos Profesional generados.")

    generate_profesional.short_description = "Generar 5 códigos Profesional"

    def generate_enterprise(self, request, queryset):
        for _ in range(3):
            LicenseCode.generate("enterprise")
        self.message_user(request, "3 códigos Enterprise generados.")

    generate_enterprise.short_description = "Generar 3 códigos Enterprise"


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = [
        "wompi_reference",
        "tenant",
        "status",
        "amount_cop",
        "referral_code",
        "created_at",
    ]
    list_filter = ["status", "referral_code"]
    search_fields = ["wompi_reference", "referral_code", "tenant__name"]
    readonly_fields = [f.name for f in Payment._meta.fields]
    list_select_related = ["tenant"]

    @admin.display(description="Monto (COP)")
    def amount_cop(self, obj):
        return f"${obj.amount_in_cents / 100:,.0f}"

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(WompiEvent)
class WompiEventAdmin(admin.ModelAdmin):
    """Read only: what Wompi sent and what TerraCore did with it."""

    list_display = ("received_at", "transaction_id", "status", "outcome", "reference", "detail")
    list_filter = ("outcome", "status", "environment")
    search_fields = ("transaction_id", "reference")
    readonly_fields = [f.name for f in WompiEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
