from django.contrib import admin

from .models import Sede, UserSedePermission


@admin.register(Sede)
class SedeAdmin(admin.ModelAdmin):
    list_display = ("nombre", "tipo", "tenant", "is_active", "created_at")
    list_filter = ("tipo", "is_active")
    search_fields = ("nombre", "tenant__name")
    date_hierarchy = "created_at"


@admin.register(UserSedePermission)
class UserSedePermissionAdmin(admin.ModelAdmin):
    list_display = ("user", "sede", "role", "tenant", "created_at")
    list_filter = ("role",)
    search_fields = ("user__email", "sede__nombre", "tenant__name")
    date_hierarchy = "created_at"
