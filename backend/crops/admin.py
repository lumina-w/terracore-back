from django.contrib import admin

from core.admin_mixins import ReadOnlyModelAdmin

from .models import Crop


@admin.register(Crop)
class CropAdmin(ReadOnlyModelAdmin):
    list_display = ("code", "type", "variety", "area_hectares", "status", "tenant", "created_at")
    list_filter = ("type", "status")
    search_fields = ("code", "variety", "tenant__name")
