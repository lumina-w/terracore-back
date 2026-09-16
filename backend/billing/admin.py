from django.contrib import admin

from .models import LicenseCode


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
