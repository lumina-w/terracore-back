from django.contrib import admin

from core.admin_mixins import ReadOnlyModelAdmin
from inventory.models import Supply, Tool


@admin.register(Supply)
class SupplyAdmin(ReadOnlyModelAdmin):
    list_display = ("code", "name", "category", "quantity", "unit", "tenant")
    list_filter = ("category",)
    search_fields = ("code", "name", "tenant__name")


@admin.register(Tool)
class ToolAdmin(ReadOnlyModelAdmin):
    list_display = ("code", "name", "condition", "tenant")
    list_filter = ("condition",)
    search_fields = ("code", "name", "tenant__name")
