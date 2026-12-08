from django.contrib import admin

from core.admin_mixins import ReadOnlyModelAdmin
from crops.models import Crop


@admin.register(Crop)
class CropAdmin(ReadOnlyModelAdmin):
    list_display = (
        "code",
        "name",
        "type",
        "variety",
        "location",
        "area_hectares",
        "status",
        "tenant",
        "created_at",
    )
    list_filter = ("type", "status")
    search_fields = ("code", "name", "variety", "location", "tenant__name")
