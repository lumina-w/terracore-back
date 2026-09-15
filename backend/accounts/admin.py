from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import User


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
