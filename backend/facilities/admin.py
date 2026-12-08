from django.contrib import admin

from facilities.models import Facility, UserFacilityPermission


@admin.register(Facility)
class FacilityAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "tenant", "is_active", "created_at")
    list_filter = ("type", "is_active")
    search_fields = ("name", "tenant__name")
    date_hierarchy = "created_at"


@admin.register(UserFacilityPermission)
class UserFacilityPermissionAdmin(admin.ModelAdmin):
    list_display = ("user", "facility", "role", "tenant", "created_at")
    list_filter = ("role",)
    search_fields = ("user__email", "facility__name", "tenant__name")
    date_hierarchy = "created_at"
