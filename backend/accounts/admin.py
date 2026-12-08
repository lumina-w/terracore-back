from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from accounts.models import LoginLocation, User, VerificationRequest


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("email", "tenant", "role", "is_active", "last_login")
    list_filter = ("role", "is_active")
    search_fields = ("email", "tenant__name")
    ordering = ("email",)
    readonly_fields = ("id", "last_login")

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Información", {"fields": ("full_name", "tenant", "role")}),
        ("Permisos", {"fields": ("is_active", "is_staff", "is_superuser")}),
        ("Fechas", {"fields": ("last_login",)}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2", "tenant", "role"),
            },
        ),
    )
    filter_horizontal = ()


class VerificationRequestAdmin(admin.ModelAdmin):
    """Manual review: compare the documents with the name, document and NIT, then decide.

    Approving or refusing (with a reason the admin can act on) deletes the files.
    """

    list_display = ("full_name", "tenant", "status", "includes_company", "submitted_at")
    list_filter = ("status",)
    search_fields = ("full_name", "documento", "nit", "tenant__name")
    readonly_fields = (
        "tenant",
        "submitted_by",
        "status",
        "full_name",
        "documento_tipo",
        "documento",
        "nit",
        "includes_company",
        "consent_at",
        "submitted_at",
        "reviewed_at",
        "reviewed_by",
        "documents",
    )
    fields = readonly_fields + ("rejection_reason",)
    actions = ("approve",)

    def has_add_permission(self, request):
        return False

    @admin.display(description="Documentos")
    def documents(self, obj):
        from django.urls import reverse
        from django.utils.html import format_html_join

        links = [
            (reverse("verification-file", args=[obj.pk, field]), label)
            for field, label in (
                ("id_front", "Documento (frente)"),
                ("id_back", "Documento (reverso)"),
                ("rut", "RUT"),
            )
            if getattr(obj, field)
        ]
        if not links:
            return "Los archivos se borraron al revisar la solicitud."
        return format_html_join(" · ", '<a href="{}" target="_blank" rel="noopener">{}</a>', links)

    @admin.action(description="Aprobar las solicitudes seleccionadas")
    def approve(self, request, queryset):
        from accounts.verification import review_verification

        done = 0
        for req in queryset.filter(status=VerificationRequest.Status.PENDING):
            review_verification(req, approve=True, reviewer=request.user)
            done += 1
        self.message_user(request, f"{done} solicitud(es) aprobada(s).")

    def save_model(self, request, obj, form, change):
        # Writing a reason on a pending request refuses it (and deletes its files).
        from accounts.verification import review_verification

        reason = (obj.rejection_reason or "").strip()
        if change and obj.status == VerificationRequest.Status.PENDING and reason:
            review_verification(obj, approve=False, reviewer=request.user, reason=reason)
            return
        super().save_model(request, obj, form, change)


admin.site.register(VerificationRequest, VerificationRequestAdmin)


@admin.register(LoginLocation)
class LoginLocationAdmin(admin.ModelAdmin):
    list_display = ("user", "tenant", "latitude", "longitude", "accuracy_meters", "created_at")
    list_filter = ("tenant",)
    search_fields = ("user__email", "tenant__name")
    readonly_fields = (
        "user",
        "tenant",
        "latitude",
        "longitude",
        "accuracy_meters",
        "consented_at",
        "created_at",
    )
    ordering = ("-created_at",)
