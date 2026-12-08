from django.contrib import admin

from core.admin_mixins import ReadOnlyModelAdmin
from health.models import VaccineRecord


@admin.register(VaccineRecord)
class VaccineRecordAdmin(ReadOnlyModelAdmin):
    list_display = ("code", "vaccine_name", "animal", "applied_at", "expires_at", "tenant")
    search_fields = ("code", "vaccine_name", "tenant__name")
    date_hierarchy = "applied_at"
